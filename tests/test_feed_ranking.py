"""
Phase 44 — Opportunity Feed global ranking + pagination.

- Eligible universe: canonical + visible (+ company filter), never the
  recency-capped 100. Ranked globally by real priority rank, paged after.
- Baselines prefer persisted match_details_json; fresh fills are written
  back (fill-if-absent) so later pages never rescore.
- DB parts run on the isolated TEST database only (require_isolated_test_db
  is fail-closed: unusable TEST DB skips, NEVER production).
"""
import json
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


def _one(client, sql, args=None):
    conn = client._conn()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args) if args is not None else cur.execute(sql)
            return cur.fetchone()
    finally:
        client._put_conn(conn)


def _seed(client, marker, n, company="FeedCo", baseline_score=70, start_day=28, hidden_at=None, dup_of=None, canon=None, urltag="job"):
    """Seed n canonical visible rows, newest-first (i=0 newest)."""
    from datetime import datetime, timedelta
    urls = []
    base = datetime(2026, 6, 30, 0, 0, 0)
    for i in range(n):
        url = f"https://feed.io/{marker}/{urltag}-{i}"
        baseline = json.dumps({"final_score": baseline_score}) if baseline_score is not None else None
        _exec(client,
              "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at, match_details_json, canonical_id, is_duplicate_of, hidden_at, fit_score)"
              " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
              (f"Feed Role {i}", f"{company} {marker}", "Remote", url, "Python role",
               "test", (base - timedelta(minutes=i)).isoformat(), baseline,
               canon or f"feedcanon-{marker}-{urltag}-{i}", dup_of, hidden_at, baseline_score))
        urls.append(url)
    return urls


def _wipe(client, marker):
    _exec(client, "DELETE FROM jobs WHERE url LIKE %s", (f"%{marker}%",))


def _feed(client, **params):
    """Call the real endpoint with get_db pointed at TEST (no prod touch)."""
    import ui.app as appmod
    import unittest.mock as _mock
    with _mock.patch.object(appmod, "get_db", return_value=client):
        appmod.app.config["TESTING"] = True
        tc = appmod.app.test_client()
        qs = "&".join(f"{k}={v}" for k, v in params.items())
        return tc.get(f"/api/jobs/prioritized?{qs}" if qs else "/api/jobs/prioritized")


# universe beyond 100: oldest rows reachable, contiguous pages, exact count
def test_global_universe_beyond_100():
    client = _client()
    marker = f"fd-{uuid.uuid4().hex[:8]}"
    try:
        urls = _seed(client, marker, 120, baseline_score=70)
        r1 = _feed(client, company=marker, page_size=30)
        b1 = r1.get_json()
        assert r1.status_code == 200
        assert b1["filtered_total"] == 120, b1.get("filtered_total")
        assert b1["total_pages"] == 4 and b1["has_next"] is True and b1["has_previous"] is False
        seen = []
        for pg in range(1, 5):
            b = _feed(client, company=marker, page=pg, page_size=30).get_json()
            seen.extend([j["job"]["url"] for j in b["jobs"]])
        assert len(seen) == 120 and len(set(seen)) == 120
        assert set(seen) == set(urls)
        # oldest seeded row (outside any recency-100 window) is reachable
        assert urls[-1] in seen
    finally:
        _wipe(client, marker)


# tier order respected globally (controlled tiers, real rank function)
def test_tier_order_global(monkeypatch):
    from core.services import application_priority_service as aps
    from core.services.application_priority_service import ApplicationPriority
    tiers = {}
    def fake_evaluate(self, job_id, match_result, discovered_date, has_description, source, application_url, recruiter_email_exists):
        tier = "HOT" if job_id % 3 == 0 else ("WARM" if job_id % 3 == 1 else "COLD")
        tiers[job_id] = tier
        return ApplicationPriority(job_id=job_id, tier=tier, factors={}, explanation="t", uncertainty=[])
    monkeypatch.setattr(aps.ApplicationPriorityService, "evaluate", fake_evaluate)
    client = _client()
    marker = f"fd-{uuid.uuid4().hex[:8]}"
    try:
        _seed(client, marker, 12, baseline_score=70)
        b = _feed(client, company=marker, page_size=30).get_json()
        got_tiers = [j["priority"]["tier"] for j in b["jobs"]]
        assert got_tiers == sorted(got_tiers, key=lambda t: {"HOT": 0, "WARM": 1, "COLD": 2}[t])
        assert set(got_tiers) == {"HOT", "WARM", "COLD"}
    finally:
        _wipe(client, marker)


# stable reruns: identical order twice
def test_stable_reruns():
    client = _client()
    marker = f"fd-{uuid.uuid4().hex[:8]}"
    try:
        _seed(client, marker, 40, baseline_score=70)
        a = [j["job"]["url"] for j in _feed(client, company=marker, page=1, page_size=30).get_json()["jobs"]]
        b = [j["job"]["url"] for j in _feed(client, company=marker, page=1, page_size=30).get_json()["jobs"]]
        assert a == b and len(a) == 30
    finally:
        _wipe(client, marker)


# hidden + duplicates excluded from universe
def test_hidden_duplicates_excluded():
    client = _client()
    marker = f"fd-{uuid.uuid4().hex[:8]}"
    try:
        urls = _seed(client, marker, 5, baseline_score=70)
        hid = _one(client, "SELECT id FROM jobs WHERE url=%s", (urls[0],))[0]
        client.set_job_hidden(hid, True)
        _exec(client, "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at, match_details_json, canonical_id, is_duplicate_of) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
              ("Feed Role X", f"FeedCo {marker}", "Remote", f"https://feed.io/{marker}/dup", "x", "test",
               "2026-06-01T00:00:00", json.dumps({"final_score": 70}), f"canon-{marker}", str(hid)))
        b = _feed(client, company=marker, page_size=30).get_json()
        got = {j["job"]["url"] for j in b["jobs"]}
        assert urls[0] not in got and f"https://feed.io/{marker}/dup" not in got
        assert b["filtered_total"] == 4
    finally:
        _wipe(client, marker)


# company filter before ranking (+ exact count)
def test_company_filter_before_ranking():
    client = _client()
    marker = f"fd-{uuid.uuid4().hex[:8]}"
    try:
        _seed(client, marker, 10, company="FeedCo", baseline_score=70, urltag="feed")
        _seed(client, marker, 4, company="OtherCo", baseline_score=95, urltag="other")
        b = _feed(client, company=f"OtherCo {marker}", page_size=30).get_json()
        assert b["filtered_total"] == 4
        assert all(f"OtherCo {marker}" in j["job"]["company"] for j in b["jobs"])
    finally:
        _wipe(client, marker)


# write-through: missing baselines persisted once, second request skips LLM fill
def test_write_through_no_rescore(monkeypatch):
    import ui.app as appmod
    client = _client()
    marker = f"fd-{uuid.uuid4().hex[:8]}"
    try:
        urls = _seed(client, marker, 4, baseline_score=None)
        calls = {"n": 0}

        class _FakeSvc:
            def analyze(self, **kw):
                calls["n"] += 1
                return {"final_score": 72}

            def to_json(self, analysis):
                return json.dumps({"final_score": 72})

        monkeypatch.setattr(appmod, "_build_match_service", lambda: _FakeSvc())
        updated_ids = []
        orig_update = client.update_job_match.__func__

        def spy_update(self, job_id, match_json, fit_score=None):
            updated_ids.append(job_id)
            return orig_update(self, job_id, match_json, fit_score)

        monkeypatch.setattr(type(client), "update_job_match", spy_update)
        b1 = _feed(client, company=marker, page_size=30).get_json()
        assert b1["filtered_total"] == 4
        first_calls = calls["n"]
        assert first_calls == 4
        # baselines now persisted
        for u in urls:
            row = _one(client, "SELECT match_details_json FROM jobs WHERE url=%s", (u,))
            assert row[0] is not None and "72" in str(row[0]), f"no persisted baseline for {u}; updates went to {updated_ids}"
        b2 = _feed(client, company=marker, page_size=30).get_json()
        assert b2["filtered_total"] == 4
        assert calls["n"] == first_calls, "page 2/warm request must not rescore"
    finally:
        _wipe(client, marker)


# edges: empty, beyond-final, invalid params, all-hidden
def test_feed_edges():
    client = _client()
    marker = f"fd-{uuid.uuid4().hex[:8]}"
    try:
        r = _feed(client, company=f"nomatch-{marker}")
        b = r.get_json()
        assert r.status_code == 200 and b["jobs"] == [] and b["filtered_total"] == 0
        assert b["total_pages"] == 0 and b["has_next"] is False
        for params, code in [({"page": "0"}, 400), ({"page": "abc"}, 400),
                             ({"page_size": "0"}, 400), ({"page_size": "101"}, 400)]:
            assert _feed(client, **params).status_code == code, params
        urls = _seed(client, marker, 3, baseline_score=70)
        for u in urls:
            jid = _one(client, "SELECT id FROM jobs WHERE url=%s", (u,))[0]
            client.set_job_hidden(jid, True)
        b2 = _feed(client, company=marker).get_json()
        assert b2["jobs"] == [] and b2["filtered_total"] == 0
        r3 = _feed(client, company=marker, page=9)
        assert r3.get_json()["jobs"] == []
    finally:
        _wipe(client, marker)


# hide moves counts; unhide restores
def test_hide_moves_feed_counts():
    client = _client()
    marker = f"fd-{uuid.uuid4().hex[:8]}"
    try:
        urls = _seed(client, marker, 3, baseline_score=70)
        assert _feed(client, company=marker).get_json()["filtered_total"] == 3
        jid = _one(client, "SELECT id FROM jobs WHERE url=%s", (urls[0],))[0]
        client.set_job_hidden(jid, True)
        assert _feed(client, company=marker).get_json()["filtered_total"] == 2
        client.set_job_hidden(jid, False)
        assert _feed(client, company=marker).get_json()["filtered_total"] == 3
    finally:
        _wipe(client, marker)


# frontend contract (PRD phase 3): the ranked feed now feeds Today's shortlist;
# the old feed-as-kanban page became the Applications board.
def test_frontend_feed_contract():
    from pathlib import Path
    repo = Path(__file__).parent.parent
    assert not (repo / "frontend" / "src" / "pages" / "opportunities.tsx").exists()
    board = (repo / "frontend" / "src" / "components" / "applications" / "applications-board.tsx").read_text(encoding="utf-8", errors="ignore")
    assert "useMoveApplication" in board and '"saved"' in board and '"closed"' in board
    hooks = (repo / "frontend" / "src" / "hooks" / "use-jobs.ts").read_text(encoding="utf-8", errors="ignore")
    assert "jobs-prioritized" in hooks and "fetchPrioritizedMeta" in hooks


# copy lock: no global-best overstatement on the feed; discover is a library
# surface (Phase 47: "Best matches" tagline removed from Discover, which now
# uses library wording; the feed keeps its own ranking-oriented copy).
def test_feed_copy_lock():
    from pathlib import Path
    repo = Path(__file__).parent.parent
    today = (repo / "frontend" / "src" / "components" / "today" / "today-shortlist.tsx").read_text(encoding="utf-8", errors="ignore")
    assert "Best matches based on your profile" not in today
    discover = (repo / "frontend" / "src" / "pages" / "discover-jobs.tsx").read_text(encoding="utf-8", errors="ignore")
    assert "Best matches based on your profile" not in discover
    assert "Open jobs that match your roles, level and places" in discover
