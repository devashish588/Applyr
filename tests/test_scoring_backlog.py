"""Scoring backlog: the free fit rules run on every new job first, the jobs they turn
down are saved in one batch with their reasons, and only the rest count toward
MAX_JOBS_SCORED_PER_RUN (before, 140 of 150 slots went to rule rejections)."""
import json
import uuid
from unittest.mock import MagicMock, patch

from tests.conftest import require_isolated_test_db
from tests.test_job_hide import _exec, _one


def test_batch_save_follows_insert_job_rules():
    client = require_isolated_test_db()
    m = uuid.uuid4().hex[:8]
    base = f"https://boards.example-{m}.io"
    try:
        # an existing job, and a hidden canonical family
        _exec(client, "INSERT INTO jobs (title, company, location, url, source, scraped_at, last_seen_at, canonical_id)"
                      " VALUES ('Old', %s, 'Remote', %s, 'test', '2026-01-01', '2026-01-01', %s)",
              (f"Co{m}", f"{base}/old", f"canon-old-{m}"))
        from core.services.job_canonical_service import compute_canonical_id
        hid_url = f"{base}/hid-1"
        hid_cid = compute_canonical_id("Hidden Role", f"Co{m}", "Pune", hid_url)
        _exec(client, "INSERT INTO jobs (title, company, location, url, source, scraped_at, canonical_id, hidden_at)"
                      " VALUES ('Hidden Role', %s, 'Pune', %s, 'test', '2026-01-01', %s, '2026-01-02')",
              (f"Co{m}", f"{base}/hid-0", hid_cid))
        items = [
            ({"title": "Old", "company": f"Co{m}", "url": f"{base}/old", "source": "test"}, ["Outside India"]),
            ({"title": "Senior Dev", "company": f"Co{m}", "location": "Berlin", "url": f"{base}/new-1", "source": "test",
              "description_snippet": "We need 5+ years of experience.", "posted_at": "2026-12-20"},
             ["Asks for 5+ years", "Outside India"]),
            ({"title": "Hidden Role", "company": f"Co{m}", "location": "Pune", "url": hid_url, "source": "test"},
             ["Not one of your target roles"]),
        ]
        assert client.insert_jobs_batch(items) == 2
        assert _one(client, "SELECT COUNT(*) FROM jobs WHERE url = %s", (f"{base}/old",))[0] == 1
        assert _one(client, "SELECT last_seen_at > '2026-01-01' FROM jobs WHERE url = %s", (f"{base}/old",))[0]
        st, flags, lo, posted, score = _one(client, "SELECT status, fit_flags, exp_min_years, posted_at, real_score "
                                                    "FROM jobs WHERE url = %s", (f"{base}/new-1",))
        assert st == "skipped" and json.loads(flags) == ["Asks for 5+ years", "Outside India"]
        assert lo == 5 and posted == "2026-12-20" and score is not None
        assert _one(client, "SELECT hidden_at IS NOT NULL FROM jobs WHERE url = %s", (hid_url,))[0]
    finally:
        _exec(client, "DELETE FROM jobs WHERE url LIKE %s", (f"{base}/%",))


def test_cap_counts_only_jobs_that_pass_the_rules(monkeypatch):
    from pipeline.orchestrator import Orchestrator
    monkeypatch.setenv("MAX_JOBS_SCORED_PER_RUN", "2")
    jobs = [{"title": f"J{i}", "company": "C", "url": f"https://x.io/{i}", "location": "Berlin" if i < 6 else "Pune"}
            for i in range(9)]
    orch = Orchestrator.__new__(Orchestrator)
    orch.results = {"skipped": 0}
    orch._emit = lambda *a, **k: None
    db = MagicMock()
    db.insert_jobs_batch.side_effect = lambda items, status: len(items)
    with patch("core.services.fit_rules.fit_context", return_value=({}, {}, {})), \
            patch("core.services.fit_rules.check", side_effect=lambda j, *a: ["Outside India"] if j["location"] == "Berlin" else []), \
            patch("db.db_client.get_db", return_value=db), \
            patch.object(Orchestrator, "_record_batch_attributions", lambda self, js: None):
        kept = orch._save_rule_rejections(jobs)
    assert [j["title"] for j in kept] == ["J6", "J7", "J8"]       # order kept
    saved = db.insert_jobs_batch.call_args[0][0]
    assert len(saved) == 6 and saved[0][1] == ["Outside India"]    # one batch, with reasons
    assert orch.results["skipped"] == 6


def test_batch_with_repeated_job_identity_links_copies():
    """Two listings of the same job (same title, company and place) in one batch:
    production allows one canonical row per identity, so the second links to the first."""
    client = require_isolated_test_db()
    m = uuid.uuid4().hex[:8]
    a, b = f"https://jobs.same-{m}.io", f"https://other-{m}.io"
    job = {"title": "Data Analyst", "company": f"Twin{m}", "location": "Remote", "source": "test"}
    items = [({**job, "url": f"{a}/1"}, ["Outside India"]),
             ({**job, "url": f"{a}/2"}, ["Outside India"]),     # same site: linked copy
             ({**job, "url": f"{b}/3"}, ["Outside India"])]     # other site: its own job identity
    try:
        assert client.insert_jobs_batch(items) == 3
        first = _one(client, "SELECT id FROM jobs WHERE url = %s", (f"{a}/1",))[0]
        assert _one(client, "SELECT is_duplicate_of FROM jobs WHERE url = %s", (f"{a}/2",))[0] == str(first)
        assert _one(client, "SELECT is_duplicate_of FROM jobs WHERE url = %s", (f"{b}/3",))[0] is None
    finally:
        _exec(client, "DELETE FROM jobs WHERE url LIKE %s OR url LIKE %s", (f"{a}/%", f"{b}/%"))
