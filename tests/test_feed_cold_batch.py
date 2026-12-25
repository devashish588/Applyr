"""
Cold feed ranking saves fresh baselines in one batch (Today shortlist speed).

A discovery run leaves new jobs with an AI fit_score but no match_details_json.
The next cold /api/today ranked them by saving each rule baseline with its own
UPDATE + COMMIT (~0.75 s each on Neon): 313 s on 2026-12-25. The feed now saves
them in one batched UPDATE, keeps the AI fit_score, and ranks in exactly the
order it did before.

DB parts run on the isolated TEST database only (require_isolated_test_db is
fail-closed: an unusable TEST DB skips, never production).
"""
import json
import uuid
from urllib.parse import urlparse
from datetime import datetime, timedelta

from tests.conftest import _resolve_test_url, require_isolated_test_db

TITLES = ["Software Engineer", "Junior Python Developer", "Senior Java Engineer", "AI Engineer Intern",
          "Data Analyst", "Backend Developer", "ML Engineer", "SDE 1"]
N = 24

# Order the pre-change code (commit 7dd745c) gave for seed_jobs(); recorded by running it.
ORDER_BEFORE = [0, 5, 6, 7, 8, 13, 15, 16, 17, 22, 23, 3, 11, 12, 14, 20, 21, 1, 2, 4, 9, 10, 18, 19]


def _test_client(monkeypatch):
    """TEST DBClient, with the services that open their own connections (resume, candidate)
    pinned to the TEST database too, so nothing here reads production."""
    client = require_isolated_test_db()
    url = _resolve_test_url()
    isolated = bool(url) and urlparse(url).path.lstrip("/") in ("applyr_test",)
    assert isolated, "TEST database URL is not applyr_test; refusing to run"
    monkeypatch.setenv("TEST_DATABASE_URL", url)
    return client


def seed_jobs(client, marker, n=N):
    """An active resume (Python, SQL) and n jobs, newest first: even ones as the pipeline
    leaves them (AI fit_score, no baseline), odd ones with a stored baseline. Times are
    relative to now so tiers repeat. Other active resumes are parked; wipe() restores them."""
    now = datetime.now()
    conn = client._conn()
    try:
        with conn.cursor() as cur:
            cur.execute("UPDATE resumes SET active=FALSE, filename=filename || %s WHERE active", (f"#parked-{marker}",))
            cur.execute(
                "INSERT INTO resumes (filename, stored_path, file_size, mime_type, status, active, uploaded_at,"
                " parsed_at, parsed_json, skills_json, roles_json, health_json, version)"
                " VALUES (%s,%s,%s,%s,%s,TRUE,%s,%s,%s,%s,%s,%s,%s)",
                (f"cold-{marker}.pdf", "/tmp/cold.pdf", 10, "application/pdf", "READY",
                 "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00",
                 json.dumps({"name": "T", "skills": ["Python", "SQL", "AWS"], "experience": []}),
                 json.dumps(["Python", "SQL", "AWS"]), json.dumps(["Software Engineer"]),
                 json.dumps({"resume_parsed": True}), 1))
            for i in range(n):
                baseline = None if i % 2 == 0 else json.dumps({"final_score": 30 + (i * 7) % 60, "_resume_version": 1})
                cur.execute(
                    "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at,"
                    " match_details_json, fit_score, canonical_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                    (TITLES[i % len(TITLES)], f"ColdCo {marker}", ["Bengaluru, India", "Remote", "Pune"][i % 3],
                     f"https://cold.io/{marker}/{i}",
                     f"We need Python, SQL and {['React', 'Java', 'AWS', 'Docker'][i % 4]}. {i % 5} years experience.",
                     "test", (now - timedelta(hours=i * 9)).isoformat(), baseline,
                     40 + (i * 11) % 50, f"cold-{marker}-{i}"))
        conn.commit()
    finally:
        client._put_conn(conn)


def wipe(client, marker):
    conn = client._conn()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM jobs WHERE url LIKE %s", (f"%{marker}%",))
            cur.execute("DELETE FROM resumes WHERE filename = %s", (f"cold-{marker}.pdf",))
            cur.execute("UPDATE resumes SET active=TRUE, filename=replace(filename, %s, '') WHERE filename LIKE %s",
                        (f"#parked-{marker}", f"%#parked-{marker}"))
        conn.commit()
    finally:
        client._put_conn(conn)


def _tier_by_baseline(self, job_id, match_result, discovered_date, has_description, source,
                      application_url, recruiter_email_exists):
    """Tier from the job's baseline score, so the order depends on the baselines the feed
    computes and saves (the real tiers hardly vary for a test resume)."""
    from core.services.application_priority_service import ApplicationPriority
    b = match_result.baseline_analysis
    score = b.final_score if b is not None else 0
    tier = "HOT" if score >= 60 else ("WARM" if score >= 45 else "COLD")
    return ApplicationPriority(job_id=job_id, tier=tier, factors={}, explanation=str(score), uncertainty=[])


def feed_order(client, marker):
    """Rank through the real endpoint with get_db on TEST; returns seed indexes, best first."""
    import unittest.mock as _mock
    import ui.app as appmod
    from core.services.application_priority_service import ApplicationPriorityService
    with _mock.patch.object(appmod, "get_db", return_value=client), \
            _mock.patch.object(ApplicationPriorityService, "evaluate", _tier_by_baseline):
        appmod.app.config["TESTING"] = True
        body = appmod.app.test_client().get(f"/api/jobs/prioritized?company={marker}&page_size=100").get_json()
    return [int(j["job"]["url"].rsplit("/", 1)[-1]) for j in body["jobs"]]


def _rows(client, marker):
    conn = client._conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT url, match_details_json, fit_score FROM jobs WHERE url LIKE %s", (f"%{marker}%",))
            return {int(u.rsplit("/", 1)[-1]): (md, fs) for u, md, fs in cur.fetchall()}
    finally:
        client._put_conn(conn)


def test_cold_feed_one_batch_same_order(monkeypatch):
    client = _test_client(monkeypatch)
    marker = f"cold-{uuid.uuid4().hex[:8]}"
    single, batches = [], []
    orig_batch = type(client).update_job_matches

    def spy_single(self, *a, **k):
        single.append(a)
        raise AssertionError("the feed must not save baselines one job at a time")

    def spy_batch(self, rows):
        rows = list(rows)
        batches.append(rows)
        return orig_batch(self, rows)

    monkeypatch.setattr(type(client), "update_job_match", spy_single)
    monkeypatch.setattr(type(client), "update_job_matches", spy_batch)
    try:
        seed_jobs(client, marker)
        cold = feed_order(client, marker)
        assert sorted(cold) == list(range(N))
        assert not single
        assert len(batches) == 1, "fresh baselines are saved in one batch"
        assert len(batches[0]) == N // 2, "only the jobs without a baseline are saved"

        rows = _rows(client, marker)
        for i, (md, fs) in rows.items():
            assert md is not None, f"job {i} has no saved baseline"
            assert fs == 40 + (i * 11) % 50, f"job {i}: the pipeline's fit_score was overwritten"

        warm = feed_order(client, marker)
        assert warm == cold, "baselines read back from the DB must rank the same"
        assert len(batches) == 1, "a warm call has nothing to save"
        assert cold == ORDER_BEFORE, "ranking order changed from the pre-change code"
    finally:
        wipe(client, marker)


def test_writeback_fit_score_keeps_pipeline_score():
    from ui.app import _writeback_fit_score as wb
    assert wb({"fit_score": None}, None, 72) == 72              # nothing stored yet
    assert wb({"fit_score": 56}, None, 72) is None              # AI score, no baseline: keep 56
    assert wb({"fit_score": 70}, {"final_score": 70}, 90) == 90  # our own older baseline: refresh
    assert wb({"fit_score": 56}, {"final_score": 70.0}, 90) is None


def test_update_job_matches_batch(monkeypatch):
    client = _test_client(monkeypatch)
    marker = f"cold-{uuid.uuid4().hex[:8]}"
    try:
        seed_jobs(client, marker, n=4)
        ids = {}
        conn = client._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT id, url FROM jobs WHERE url LIKE %s", (f"%{marker}%",))
                ids = {int(u.rsplit("/", 1)[-1]): jid for jid, u in cur.fetchall()}
        finally:
            client._put_conn(conn)
        assert client.update_job_matches([(ids[0], '{"final_score": 1}', None), (ids[1], '{"final_score": 2}', 2)]) == 2
        rows = _rows(client, marker)
        assert rows[0] == ('{"final_score": 1}', 40) and rows[1] == ('{"final_score": 2}', 2)
        assert client.update_job_matches([]) == 0
    finally:
        wipe(client, marker)
