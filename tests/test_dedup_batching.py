"""
Phase 31 — batched dedup reads: equivalence + regression + round-trip proof.

_deduplicate() prefetches url-existence and per-company candidates in ~2
queries instead of ~2N sequential round-trips, with IDENTICAL decisions
(same predicates, same evaluation order, no writes in between; any prefetch
failure falls back to the per-job path).

DB parts run on the isolated TEST database only (require_isolated_test_db is
fail-closed: unusable TEST DB skips, NEVER production).
"""
import uuid

import pytest

from tests.conftest import require_isolated_test_db


def _client():
    return require_isolated_test_db()


def _exec(client, sql, args=None):
    conn = client._conn()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args) if args is not None else cur.execute(sql)
        conn.commit()
    finally:
        client._put_conn(conn)


def _seed_jobs(client, rows):
    # rows: list of dicts -> INSERT with unique marker company suffix
    for r in rows:
        _exec(client,
              "INSERT INTO jobs (title, company, location, type, url, jd_text, canonical_id, source, is_duplicate_of)"
              " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
              (r.get("title"), r.get("company"), r.get("location"), r.get("type"),
               r.get("url"), r.get("jd_text"), r.get("canonical_id"), r.get("source"),
               r.get("is_duplicate_of")))


def _wipe_marker(client, marker):
    _exec(client, "DELETE FROM jobs WHERE company LIKE %s OR url LIKE %s",
          (f"%{marker}%", f"%{marker}%"))


def _orch():
    from pipeline.orchestrator import Orchestrator
    return Orchestrator.__new__(Orchestrator)


def _job(company, title, url, loc="Remote", jd="x"):
    return {"title": title, "company": company, "url": url, "source": "test",
            "location": loc, "type": "fulltime", "jd_text": jd}


# 1. urls_exist returns exactly the existing subset
def test_urls_exist_subset():
    client = _client()
    marker = f"obs31-{uuid.uuid4().hex[:8]}"
    try:
        _seed_jobs(client, [
            {"title": "A", "company": f"Co {marker}", "url": f"https://ex.com/{marker}/1"},
            {"title": "B", "company": f"Co {marker}", "url": f"https://ex.com/{marker}/2"},
        ])
        assert client.urls_exist([]) == set()
        got = client.urls_exist([f"https://ex.com/{marker}/1",
                                 f"https://ex.com/{marker}/NOPE",
                                 f"https://ex.com/{marker}/2"])
        assert got == {f"https://ex.com/{marker}/1", f"https://ex.com/{marker}/2"}
        assert client.url_exists(f"https://ex.com/{marker}/1") is True
        assert client.url_exists(f"https://ex.com/{marker}/NOPE") is False
    finally:
        _wipe_marker(client, marker)


# 2. batched candidates == per-job candidates EXACTLY (cap, case, blanks)
def test_find_candidates_batch_matches_per_job():
    from core.services.canonical_identity_service import get_canonical_identity_service
    client = _client()
    marker = f"cap31-{uuid.uuid4().hex[:8]}"
    big = f"BigCo {marker}"
    rows = [{"title": f"Eng {i}", "company": big, "location": "Remote", "type": "fulltime",
             "url": f"https://ex.com/{marker}/big/{i}", "jd_text": "build things",
             "canonical_id": f"{marker}-big-{i}", "source": "test"} for i in range(55)]
    rows += [
        {"title": " PM ", "company": f" MixedCase {marker} ", "location": "NY", "type": "fulltime",
         "url": f"https://ex.com/{marker}/pm", "jd_text": "ship", "canonical_id": f"{marker}-pm", "source": "t"},
        {"title": "Dup", "company": f"Other {marker}", "location": "R", "type": "fulltime",
         "url": f"https://ex.com/{marker}/dup", "jd_text": "x", "canonical_id": f"{marker}-dup",
         "source": "t", "is_duplicate_of": "5"},
    ]
    try:
        _seed_jobs(client, rows)
        svc = get_canonical_identity_service()
        conn = client._conn()
        try:
            obs_companies = [big, f"mixedcase {marker}", f"  MIXEDCASE {marker}  ", "",
                             None, f"Nope {marker}", f"Other {marker}"]
            batched = svc.find_candidates_batch(obs_companies, conn)
            for oc in obs_companies:
                per_job = svc.find_candidates({"company": oc}, conn)
                key = (oc or "").strip().lower()
                assert batched.get(key, []) == per_job, f"mismatch for {oc!r}"
            # cap honored identically: 55 seeded -> 50 returned, same rows
            assert len(batched[big.lower()]) == 50
            assert [c["id"] for c in batched[big.lower()]] == sorted(c["id"] for c in batched[big.lower()])
            # duplicate-flagged row never a candidate in either path
            assert all(c["url"] != f"https://ex.com/{marker}/dup" for c in batched[big.lower()])
        finally:
            client._put_conn(conn)
    finally:
        _wipe_marker(client, marker)


def _dedup_fixture(marker):
    # new job, exact-URL dup, cross-host dup (same T2 composite), in-batch dup
    jobs = [
        _job(f"NewCo {marker}", "Backend Engineer", f"https://new.com/{marker}/1"),
        _job(f"SeenCo {marker}", "Frontend Engineer", f"https://seen.com/{marker}/9"),
        _job(f"OtherHost {marker}", "Data Engineer", f"https://other.io/{marker}/7"),
        _job(f"NewCo {marker}", "Backend Engineer", f"https://new.com/{marker}/1"),  # in-batch dup
    ]
    seeds = [
        {"title": "Frontend Engineer", "company": f"SeenCo {marker}", "location": "Remote",
         "type": "fulltime", "url": f"https://seen.com/{marker}/9", "jd_text": "react",
         "canonical_id": f"{marker}-s", "source": "test"},
        {"title": "Data Engineer", "company": f"OtherHost {marker}", "location": "Remote",
         "type": "fulltime", "url": f"https://different.io/{marker}/zzz", "jd_text": "pipelines",
         "canonical_id": f"{marker}-o", "source": "test"},
    ]
    return jobs, seeds


# 3. batch path vs forced-fallback path produce identical splits
def test_deduplicate_batch_matches_fallback(monkeypatch):
    client = _client()
    _ = client  # guard routes shared pool at TEST; _deduplicate uses global get_db()
    marker = f"par31-{uuid.uuid4().hex[:8]}"
    jobs, seeds = _dedup_fixture(marker)
    try:
        _seed_jobs(client, seeds)
        orch = _orch()
        new_batch = orch._deduplicate([dict(j) for j in jobs])
        # force fallback: batch primitives raise
        import db.db_client as dbc
        def _boom_urls(urls):
            raise RuntimeError("boom-urls")
        from core.services import canonical_identity_service as cis
        orig_batch = cis.CanonicalIdentityService.find_candidates_batch
        def _boom_batch(self, companies, conn):
            raise RuntimeError("boom-cands")
        monkeypatch.setattr(dbc.DBClient, "urls_exist", _boom_urls)
        monkeypatch.setattr(cis.CanonicalIdentityService, "find_candidates_batch", _boom_batch)
        new_fallback = orch._deduplicate([dict(j) for j in jobs])
        assert [j["url"] for j in new_batch] == [j["url"] for j in new_fallback]
        assert len(new_batch) == 1 and new_batch[0]["url"] == f"https://new.com/{marker}/1"
    finally:
        _wipe_marker(client, marker)


# 4. deterministic round-trip proof: batch path issues O(1) read queries
def test_deduplicate_query_count(monkeypatch):
    client = _client()
    _ = client
    marker = f"cnt31-{uuid.uuid4().hex[:8]}"
    jobs = [_job(f"C{i} {marker}", f"Role {i}", f"https://cnt.io/{marker}/{i}") for i in range(12)]
    import db.db_client as dbc
    from core.services import canonical_identity_service as cis
    calls = {"urls_exist": 0, "batch": 0, "url_exists": 0, "find_candidates": 0}
    orig_urls_exist = dbc.DBClient.urls_exist
    orig_batch = cis.CanonicalIdentityService.find_candidates_batch
    orig_url_exists = dbc.DBClient.url_exists
    orig_find = cis.CanonicalIdentityService.find_candidates
    def counting_urls_exist(self, urls):
        calls["urls_exist"] += 1
        return orig_urls_exist(self, urls)
    def counting_batch(self, companies, conn):
        calls["batch"] += 1
        return orig_batch(self, companies, conn)
    def counting_url_exists(self, url):
        calls["url_exists"] += 1
        return orig_url_exists(self, url)
    def counting_find(self, obs, conn):
        calls["find_candidates"] += 1
        return orig_find(self, obs, conn)
    monkeypatch.setattr(dbc.DBClient, "urls_exist", counting_urls_exist)
    monkeypatch.setattr(cis.CanonicalIdentityService, "find_candidates_batch", counting_batch)
    monkeypatch.setattr(dbc.DBClient, "url_exists", counting_url_exists)
    monkeypatch.setattr(cis.CanonicalIdentityService, "find_candidates", counting_find)
    try:
        orch = _orch()
        new_jobs = orch._deduplicate([dict(j) for j in jobs])
        assert len(new_jobs) == 12  # all new on empty TEST slice
        assert calls["urls_exist"] == 1, calls
        assert calls["batch"] == 1, calls
        assert calls["url_exists"] == 0, calls
        assert calls["find_candidates"] == 0, calls
    finally:
        _wipe_marker(client, marker)


# 5. source accounting untouched by the batch path
def test_deduplicate_preserves_reconcile_inputs():
    client = _client()
    _ = client
    marker = f"acc31-{uuid.uuid4().hex[:8]}"
    jobs, seeds = _dedup_fixture(marker)
    try:
        _seed_jobs(client, seeds)
        from pipeline.orchestrator import reconcile_source_new_duplicates
        orch = _orch()
        new_listings = orch._deduplicate([dict(j) for j in jobs])
        per = [{"source_id": "s1", "status": "success", "adapter": "X", "mode": "JSON",
                "jobs_found": 4, "jobs_normalized": 4, "jobs_new": 0, "jobs_duplicate": 0,
                "failure_category": "SUCCESS", "run_row_id": None}]
        class _Svc:
            def finish_source_run(self, rid, res):
                pass
        attributed = [dict(j, _source_id="s1") for j in jobs]
        new_attributed = [dict(j, _source_id="s1") for j in new_listings]
        reconcile_source_new_duplicates(per, attributed, new_attributed, _Svc())
        assert per[0]["jobs_new"] + per[0]["jobs_duplicate"] == per[0]["jobs_normalized"] == 4
        assert per[0]["jobs_new"] == len(new_listings) == 1
    finally:
        _wipe_marker(client, marker)
