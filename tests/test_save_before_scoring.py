"""Jobs that pass the fit rules are saved, unscored, before AI scoring starts, so
they show on the Jobs page minutes into a run. Scoring then fills each saved row
in, and jobs past the scoring cap wait, saved, for the next run's scoring."""
import uuid
from unittest.mock import MagicMock, patch

from tests.conftest import require_isolated_test_db
from tests.test_job_hide import _exec, _one


def test_saved_unscored_job_is_scored_in_place():
    client = require_isolated_test_db()
    m = uuid.uuid4().hex[:8]
    base = f"https://boards.unscored-{m}.io"
    jobs = [{"title": f"AI Engineer {i}", "company": f"Co{m}", "location": "Bengaluru",
             "url": f"{base}/{i}", "source": "test", "description_snippet": "Build LLM apps."}
            for i in range(3)]
    try:
        assert client.insert_jobs_batch([(j, []) for j in jobs], status="found") == 3
        _exec(client, "UPDATE jobs SET hidden_at = '2026-12-01' WHERE url = %s", (f"{base}/2",))

        waiting = [r for r in client.unscored_jobs(limit=5000, exclude_urls=[f"{base}/1"])
                   if r["url"].startswith(base)]
        assert [r["url"] for r in waiting] == [f"{base}/0"]            # excluded and hidden left out
        assert waiting[0]["description_snippet"] == "Build LLM apps."  # the job agent reads this

        assert client.update_job_result(f"{base}/0", {"fit_score": 81, "tailored_resume_path": "r.pdf"},
                                        {"subject": "Hi", "body": "Hello", "to": "hr@x.io"}, status="ready")
        st, score, resume, subj, hr = _one(client, "SELECT status, fit_score, tailored_resume_path, email_subject, "
                                                   "hr_email FROM jobs WHERE url = %s", (f"{base}/0",))
        assert (st, score, resume, subj, hr) == ("ready", 81, "r.pdf", "Hi", "hr@x.io")
        assert _one(client, "SELECT COUNT(*) FROM jobs WHERE url = %s", (f"{base}/0",))[0] == 1
        assert not [r for r in client.unscored_jobs(limit=5000) if r["url"] == f"{base}/0"]

        assert client.update_job_result(f"{base}/missing", {"fit_score": 10}) is False
    finally:
        _exec(client, "DELETE FROM jobs WHERE url LIKE %s", (f"{base}/%",))


def _orch():
    from pipeline.orchestrator import Orchestrator
    orch = Orchestrator.__new__(Orchestrator)
    orch.results = {"skipped": 0}
    orch.events = []
    orch._emit = lambda step, msg, **k: orch.events.append((step, msg))
    return orch


def test_save_to_db_updates_a_saved_job_instead_of_inserting():
    orch = _orch()
    db = MagicMock()
    db.update_job_result.return_value = True
    with patch("db.db_client.get_db", return_value=db):
        orch._save_to_db({"url": "https://x.io/1"}, {"fit_score": 40}, status="skipped")
    db.update_job_result.assert_called_once_with("https://x.io/1", {"fit_score": 40}, None, status="skipped")
    db.insert_job.assert_not_called()

    db.reset_mock()
    db.update_job_result.return_value = False                      # not saved yet: a pasted job
    with patch("db.db_client.get_db", return_value=db):
        orch._save_to_db({"url": "manual-1"}, {"fit_score": 70}, status="ready")
    db.insert_job.assert_called_once()


def test_unscored_jobs_are_saved_and_backlog_joins_scoring():
    from pipeline.orchestrator import Orchestrator
    orch = _orch()
    db = MagicMock()
    db.insert_jobs_batch.side_effect = lambda items, status: len(items)
    db.unscored_jobs.return_value = [{"title": "Older", "url": "https://x.io/old"}]
    new = [{"title": "New", "url": "https://x.io/new"}]
    with patch("db.db_client.get_db", return_value=db), \
            patch.object(Orchestrator, "_record_batch_attributions", lambda self, js: None):
        assert orch._save_unscored(new) == 1
        merged = orch._with_backlog(new)
    items = db.insert_jobs_batch.call_args[0][0]
    assert items == [(new[0], [])] and db.insert_jobs_batch.call_args[1]["status"] == "found"
    assert orch.events[0][0] == "jobs_saved" and "Jobs page" in orch.events[0][1]
    assert db.unscored_jobs.call_args[1]["exclude_urls"] == ["https://x.io/new"]
    assert [j["title"] for j in merged] == ["New", "Older"]
    assert orch.results["jobs_backlog"] == 1
