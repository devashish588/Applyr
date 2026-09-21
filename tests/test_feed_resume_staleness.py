"""
Phase 45 — resume→match staleness guard (cross-phase: Phase 42 → Phase 44).

Contract: a Resume Studio edit bumps resumes.version; persisted
match_details_json baselines are resume-derived evidence and MUST NOT be
silently reused after the resume moves on. Freshly persisted baselines carry
a "_resume_version" marker; missing/mismatched markers recompute once
(then re-marked). No active resume preserves legacy reuse (no LLM spend);
recompute failure restores the previous baseline (never unscored).

DB parts run on the isolated TEST database only (require_isolated_test_db
is fail-closed: unusable TEST DB skips, NEVER production).
"""
import json
import os
import uuid

import pytest

from tests.conftest import require_isolated_test_db


def _ensure_test_env():
    """Pin service-layer DB resolution at TEST (belt + suspenders).

    require_isolated_test_db validates isolation; some services resolve the
    DB from TEST_DATABASE_URL at call time, so export the derived TEST URL
    explicitly and refuse anything pointing at production.
    """
    prod = os.getenv("DATABASE_URL", "")
    test_url = os.getenv("TEST_DATABASE_URL", "")
    if not test_url and prod:
        if "/neondb?" in prod:
            test_url = prod.replace("/neondb?", "/applyr_test?")
        else:
            test_url = prod.replace("/neondb", "/applyr_test")
    assert test_url, "no TEST database URL derivable; refusing to run"
    from urllib.parse import urlparse
    dbname = urlparse(test_url).path.lstrip("/").split("?")[0].split("/")[0]
    assert dbname and dbname != "neondb" and test_url != prod, "TEST URL not isolated; refusing to run"
    os.environ["TEST_DATABASE_URL"] = test_url


def _client():
    client = require_isolated_test_db()
    _ensure_test_env()
    return client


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


def _all(client, sql, args=None):
    conn = client._conn()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args) if args is not None else cur.execute(sql)
            return cur.fetchall()
    finally:
        client._put_conn(conn)


def _seed_resume(client, version=1, skills=("Python",)):
    _exec(client, """CREATE TABLE IF NOT EXISTS resume_data (
        id SERIAL PRIMARY KEY, filename TEXT, file_size INTEGER, uploaded_at TEXT,
        parsed_at TEXT, parse_status TEXT DEFAULT 'pending',
        parsed_json TEXT, skills_json TEXT, roles_json TEXT, health_json TEXT)""")
    _exec(client, """INSERT INTO resumes (filename, stored_path, file_size, mime_type, status, active,
        uploaded_at, parsed_at, parsed_json, skills_json, roles_json, health_json, version)
        VALUES (%s,%s,%s,%s,%s,TRUE,%s,%s,%s,%s,%s,%s,%s)""",
          ("r.pdf", "/tmp/r.pdf", 10, "application/pdf", "READY",
           "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00",
           json.dumps({"name": "T", "skills": list(skills)}), json.dumps(list(skills)),
           json.dumps([]), json.dumps({"resume_parsed": True}), version))


def _seed_job(client, marker, baseline=None):
    url = f"https://stale.io/{marker}/a"
    _exec(client, """INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at,
        match_details_json, fit_score) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
          ("T", f"StaleCo {marker}", "R", url, "Python role", "test",
           "2026-06-01T00:00:00",
           json.dumps(baseline) if baseline is not None else None,
           (baseline or {}).get("final_score")))
    return url


def _wipe(client, marker):
    _exec(client, "DELETE FROM jobs WHERE url LIKE %s", (f"%{marker}%",))
    _exec(client, "DELETE FROM resumes WHERE filename='r.pdf'")
    _exec(client, "DELETE FROM resume_data")


class _FakeMatch:
    """Deterministic stand-in for the LLM match service (counts calls)."""

    def __init__(self, score, calls):
        self._score = score
        self._calls = calls

    def analyze(self, **kw):
        self._calls["n"] += 1
        return {"final_score": self._score}

    def to_json(self, analysis):
        return json.dumps({"final_score": self._score})


def _feed(client, score, calls, **params):
    import ui.app as appmod
    import unittest.mock as _mock
    with _mock.patch.object(appmod, "get_db", return_value=client):
        with _mock.patch.object(appmod, "_build_match_service", lambda: _FakeMatch(score, calls)):
            appmod.app.config["TESTING"] = True
            tc = appmod.app.test_client()
            qs = "&".join(f"{k}={v}" for k, v in params.items())
            return tc.get(f"/api/jobs/prioritized?{qs}" if qs else "/api/jobs/prioritized")


def _persisted_baseline(client, marker):
    row = _one(client, "SELECT match_details_json FROM jobs WHERE url LIKE %s", (f"%{marker}%",))
    return json.loads(row[0]) if row and row[0] else None


# stale baseline (pre-edit) is recomputed after a Resume Studio edit + re-marked
def test_stale_baseline_recomputed_after_resume_edit():
    from core.services.master_resume_service import get_master_resume_service
    client = _client()
    marker = f"stale-{uuid.uuid4().hex[:8]}"
    parked = [r[0] for r in _all(client, "SELECT id FROM resumes WHERE active")]
    _exec(client, "UPDATE resumes SET active=FALSE WHERE active")
    try:
        _seed_resume(client, version=1)
        _seed_job(client, marker)
        calls = {"n": 0}
        b1 = _feed(client, 70, calls, company=marker, page_size=30).get_json()
        assert b1["filtered_total"] == 1
        assert b1["jobs"][0]["baseline_analysis"]["final_score"] == 70
        assert calls["n"] == 1
        assert _persisted_baseline(client, marker).get("_resume_version") == 1

        rec = get_master_resume_service().get_active()
        assert rec["version"] == 1
        edited = dict(rec["parsed_json"])
        edited["skills"] = ["Python", "Rust", "Go", "Kubernetes"]
        out = get_master_resume_service().update_structured(edited, rec["version"])
        assert out["version"] == 2

        b2 = _feed(client, 90, calls, company=marker, page_size=30).get_json()
        assert b2["jobs"][0]["baseline_analysis"]["final_score"] == 90
        assert calls["n"] == 2, "stale baseline must be recomputed after resume edit"
        stored = _persisted_baseline(client, marker)
        assert stored["final_score"] == 90 and stored.get("_resume_version") == 2
    finally:
        for rid in parked:
            _exec(client, "UPDATE resumes SET active=TRUE WHERE id=%s", (rid,))
        _wipe(client, marker)


# fresh (current-version) baselines are reused — no wasted recompute
def test_fresh_baseline_not_recomputed():
    client = _client()
    marker = f"fresh-{uuid.uuid4().hex[:8]}"
    parked = [r[0] for r in _all(client, "SELECT id FROM resumes WHERE active")]
    _exec(client, "UPDATE resumes SET active=FALSE WHERE active")
    try:
        _seed_resume(client, version=1)
        _seed_job(client, marker)
        calls = {"n": 0}
        b1 = _feed(client, 70, calls, company=marker, page_size=30).get_json()
        assert b1["jobs"][0]["baseline_analysis"]["final_score"] == 70
        assert calls["n"] == 1
        b2 = _feed(client, 90, calls, company=marker, page_size=30).get_json()
        assert b2["jobs"][0]["baseline_analysis"]["final_score"] == 70
        assert calls["n"] == 1, "fresh baseline must be reused without recompute"
    finally:
        for rid in parked:
            _exec(client, "UPDATE resumes SET active=TRUE WHERE id=%s", (rid,))
        _wipe(client, marker)


# no active resume: legacy unmarked baselines are reused (no LLM spend)
def test_no_resume_legacy_reuse():
    client = _client()
    marker = f"nores-{uuid.uuid4().hex[:8]}"
    # Order-independent: park any stray active resumes, restore afterwards.
    parked = [r[0] for r in _all(client, "SELECT id FROM resumes WHERE active")]
    _exec(client, "UPDATE resumes SET active=FALSE WHERE active")
    try:
        assert _one(client, "SELECT COUNT(*) FROM resumes WHERE active")[0] == 0
        _seed_job(client, marker, baseline={"final_score": 62})
        calls = {"n": 0}
        b = _feed(client, 90, calls, company=marker, page_size=30).get_json()
        assert b["jobs"][0]["baseline_analysis"]["final_score"] == 62
        assert calls["n"] == 0, "no-resume path must not spend LLM calls"
    finally:
        for rid in parked:
            _exec(client, "UPDATE resumes SET active=TRUE WHERE id=%s", (rid,))
        _wipe(client, marker)
