"""
A fresh server's first Today call (and every server start) makes fewer, overlapping
Neon round trips.

The first /api/today after a restart took ~16 s on production data and ~18 s on
the test database, almost all of it waiting on Neon one round trip at a time.
The feed now reads jobs, recruiters and the active resume at the same time,
reads the resume once instead of twice, sends reads without BEGIN/ROLLBACK, and
checks the optional jobs columns in one query. Startup skips work that changes
nothing. The shortlist order is unchanged (test_feed_cold_batch.py keeps
checking it against the order recorded before any of these changes).
"""
import contextvars
import threading
import time

import pytest

from tests.conftest import require_isolated_test_db
from tests.test_feed_cold_batch import ORDER_BEFORE, _test_client, feed_order, seed_jobs, wipe


def test_in_parallel_overlaps_keeps_order_and_raises():
    import ui.app as app

    def slow(v):
        def f():
            time.sleep(0.3)
            return v
        return f

    t = time.perf_counter()
    assert app._in_parallel(slow(1), slow(2), slow(3)) == [1, 2, 3]
    assert time.perf_counter() - t < 0.8, "the reads overlap"

    def boom():
        raise ValueError("read failed")

    with pytest.raises(ValueError, match="read failed"):
        app._in_parallel(slow(1), boom)


def test_in_parallel_sees_the_request_and_context():
    import ui.app as app
    from core.services import auth_service
    var = contextvars.ContextVar("probe", default=None)
    var.set("caller")
    with app.app.test_request_context("/api/today"):
        from flask import session
        session["user_id"] = 42
        seen = app._in_parallel(lambda: (auth_service.current_user_id(), var.get(), threading.current_thread().name))
    user, value, thread = seen[0]
    assert user == 42 and value == "caller"
    assert thread != threading.current_thread().name, "it really ran on another thread"


def test_ranked_feed_reads_the_active_resume_once(monkeypatch):
    client = _test_client(monkeypatch)
    import ui.app as app
    from core.services import master_resume_service as mrs
    marker = "once-" + str(int(time.time() * 1000))
    calls = []
    real = mrs.MasterResumeService.get_active

    def counting(self, user_id=None):
        calls.append(user_id)
        return real(self, user_id=user_id)

    monkeypatch.setattr(mrs.MasterResumeService, "get_active", counting)
    seed_jobs(client, marker)
    try:
        assert feed_order(client, marker) == ORDER_BEFORE, "same ranking as before"
        # The first ranking also builds the match service for the jobs that had no
        # baseline yet, and that reads the resume on its own (unchanged). Once
        # every baseline is saved, a ranking reads the resume exactly once.
        calls.clear()
        assert feed_order(client, marker) == ORDER_BEFORE
        assert len(calls) == 1, calls
    finally:
        wipe(client, marker)


def test_resume_data_from_active_matches_the_loader(monkeypatch):
    from core.services.candidate_intelligence_service import CandidateIntelligenceService
    from core.services import master_resume_service as mrs
    active = {"status": "READY", "filename": "r.pdf", "parsed_json": {"skills": ["Python"]}, "skills_json": ["Python"]}
    monkeypatch.setattr(mrs.MasterResumeService, "get_active", lambda self, user_id=None: active)
    svc = CandidateIntelligenceService()
    assert svc.resume_data_from_active(active) == svc._load_default_resume_data()
    assert svc.resume_data_from_active(None) == {} == svc.resume_data_from_active(None, user_id=5)
    monkeypatch.setattr(svc, "_legacy_resume_data", lambda user_id=None: {"legacy": True})
    assert svc.resume_data_from_active({"status": "FAILED"}) == {"legacy": True}, "not READY falls back as before"


def test_one_query_learns_all_optional_jobs_columns():
    client = require_isolated_test_db()
    for attr in ("_trust_cols", "_fit_cols", "_posted_at_col"):
        setattr(client, attr, None)
    calls = []
    real = client._probe_job_columns

    def counting():
        calls.append(1)
        return real()

    client._probe_job_columns = counting
    try:
        has_trust = client.jobs_has_trust()
        has_fit = client.jobs_has_fit_flags()
        date_col = client.jobs_date_col()
    finally:
        del client._probe_job_columns
    assert len(calls) == 1, "one probe answers all three"
    assert isinstance(has_trust, bool) and isinstance(has_fit, bool)
    assert date_col in ("scraped_at", "COALESCE(posted_at, scraped_at)")


class _FakeCursor:
    def __init__(self, log, index_exists):
        self.log, self.index_exists = log, index_exists

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False

    def execute(self, sql, params=None):
        self.log.append(" ".join(sql.split()))

    def fetchone(self):
        return (self.index_exists,)


class _FakeConn:
    def __init__(self, log, index_exists):
        self.log, self.index_exists = log, index_exists

    def cursor(self):
        return _FakeCursor(self.log, self.index_exists)

    def commit(self):
        self.log.append("COMMIT")

    def rollback(self):
        self.log.append("ROLLBACK")


class _FakeClient:
    def __init__(self, index_exists):
        self.log = []
        self.index_exists = index_exists

    def _read_conn(self):
        return _FakeConn(self.log, self.index_exists)

    _conn = _read_conn

    def _put_conn(self, conn):
        pass


def test_recruiter_cleanup_skipped_once_the_index_exists():
    from db.db_client import DBClient
    done = _FakeClient(index_exists=True)
    DBClient._ensure_recruiter_email_unique(done)
    assert not any(q.startswith(("UPDATE", "DELETE", "CREATE")) for q in done.log), done.log

    fresh = _FakeClient(index_exists=False)
    DBClient._ensure_recruiter_email_unique(fresh)
    assert any(q.startswith("UPDATE recruiters") for q in fresh.log)
    assert any(q.startswith("CREATE UNIQUE INDEX") for q in fresh.log)


def test_startup_service_is_built_on_first_use(monkeypatch):
    import ui.app as app
    built = []

    class Fake:
        def __init__(self):
            built.append(1)

        def get_tracker(self):
            return ["ok"]

    monkeypatch.setattr(app, "StartupDiscoveryService", Fake)
    monkeypatch.setattr(app._LazyStartupService, "_svc", None)
    lazy = app._LazyStartupService()
    assert built == []
    assert lazy.get_tracker() == ["ok"] and lazy.get_tracker() == ["ok"]
    assert built == [1]
