"""
Discovery can always be started again, and never twice at once; request limits
belong to a person, not to the proxy everyone arrives through.

QA report 2026-12-30: 2.1 (an interrupted run blocked discovery for good),
2.4 (two runs could start together) and 2.2 (limits shared by every visitor).
"""
import threading
import uuid
from datetime import datetime, timedelta, timezone

import pytest

import db.db_client as dbc
from tests.conftest import require_isolated_test_db


@pytest.fixture
def db(monkeypatch):
    client = require_isolated_test_db()
    monkeypatch.setattr(dbc, "_db_instance", client)

    class Runs:
        def sql(self, query, args=(), fetch=False):
            conn = client._conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(query, args)
                    rows = cur.fetchall() if fetch else None
                conn.commit()
                return rows
            finally:
                client._put_conn(conn)

        def add(self, minutes_ago, triggered_by="scheduled", status="running", naive=True):
            run_id = f"ub-{uuid.uuid4().hex[:8]}"
            now = datetime.now() if naive else datetime.now(timezone.utc)
            self.sql("INSERT INTO run_log (run_id, triggered_by, started_at, status) VALUES (%s,%s,%s,%s)",
                     (run_id, triggered_by, (now - timedelta(minutes=minutes_ago)).isoformat(), status))
            return run_id

        def event(self, run_id, minutes_ago):
            self.sql("INSERT INTO pipeline_events (run_id, timestamp, step, message) VALUES (%s,%s,'source_done','x')",
                     (run_id, (datetime.now() - timedelta(minutes=minutes_ago)).isoformat()))

        def status(self, run_id):
            return self.sql("SELECT status FROM run_log WHERE run_id = %s", (run_id,), fetch=True)[0][0]

        def active(self):
            return self.sql("SELECT count(*) FROM run_log WHERE LOWER(status) = 'running'", fetch=True)[0][0]

        def clear(self):
            self.sql("DELETE FROM pipeline_events WHERE run_id LIKE 'ub-%%'")
            self.sql("DELETE FROM run_log WHERE LOWER(status) = 'running' OR run_id LIKE 'ub-%%'")

    runs = Runs()
    runs.clear()
    yield runs
    runs.clear()


@pytest.fixture
def web(monkeypatch):
    """The web app with the real start-a-run route, but no real discovery behind it."""
    import ui.app as webapp
    monkeypatch.setattr(webapp, "_run_pipeline_thread", lambda *a, **k: None)
    monkeypatch.setattr(webapp.limiter, "enabled", False)
    return webapp


@pytest.fixture
def scheduler(monkeypatch):
    from core.services.scheduler_service import SchedulerService
    svc = SchedulerService()
    monkeypatch.setattr(svc, "_execute_manual_run", lambda *a, **k: None)
    return svc


# ── 2.1 An interrupted run must not block discovery ──────────────────────────

def test_a_dead_run_does_not_block_a_new_one(db, web):
    dead = db.add(minutes_ago=45)
    resp = web.app.test_client().post("/api/run-now")
    assert resp.status_code == 200, resp.get_json()
    assert db.status(dead) == "TIMED_OUT"
    assert db.status(resp.get_json()["run_id"]) == "running"


def test_a_long_run_that_is_still_reporting_progress_is_not_dead(db, web):
    busy = db.add(minutes_ago=50)
    db.event(busy, minutes_ago=2)
    assert web.app.test_client().post("/api/run-now").status_code == 409
    assert db.status(busy) == "running"


def test_a_run_that_stopped_reporting_is_dead(db, web):
    dead = db.add(minutes_ago=90)
    db.event(dead, minutes_ago=40)
    assert web.app.test_client().post("/api/run-now").status_code == 200
    assert db.status(dead) == "TIMED_OUT"


def test_a_scheduled_github_run_gets_its_full_hour(db, web):
    """It saves no progress, and its script may wait 60 minutes."""
    cron = db.add(minutes_ago=50, triggered_by="cron", status="RUNNING", naive=False)
    assert web.app.test_client().post("/api/run-now").status_code == 409
    assert db.status(cron) == "RUNNING"


def test_a_scheduled_github_run_killed_midway_is_cleared(db, web):
    cron = db.add(minutes_ago=90, triggered_by="cron", status="RUNNING", naive=False)
    assert web.app.test_client().post("/api/run-now").status_code == 200
    assert db.status(cron) == "TIMED_OUT"


def test_periodic_recovery_uses_the_same_rule(db, scheduler):
    cron = db.add(minutes_ago=50, triggered_by="cron", status="RUNNING", naive=False)
    busy = db.add(minutes_ago=50)
    db.event(busy, minutes_ago=2)
    dead = db.add(minutes_ago=50)
    scheduler._recover_stuck_runs()
    assert [db.status(r) for r in (cron, busy, dead)] == ["RUNNING", "running", "TIMED_OUT"]


def test_a_lock_left_behind_on_a_pooled_connection_does_not_block(db, web):
    """Neon's pooler reuses connections, so an old session lock (43) can outlive its owner."""
    import psycopg2
    from core.services.application_service import _resolve_database_url
    leaked = psycopg2.connect(_resolve_database_url())
    try:
        with leaked.cursor() as cur:
            cur.execute("SELECT pg_try_advisory_lock(43)")
        leaked.commit()
        assert web.app.test_client().post("/api/run-now").status_code == 200
    finally:
        leaked.close()


# ── 2.4 Never two runs at once ───────────────────────────────────────────────

def test_the_scheduler_sees_a_run_started_from_the_web(db, scheduler):
    db.add(minutes_ago=1, status="running")
    assert scheduler.trigger_run("cron") == ""


def test_simultaneous_starts_give_exactly_one_run(db, web, scheduler):
    for _ in range(5):
        db.clear()
        gate, started = threading.Barrier(6), []

        def click():
            c = web.app.test_client()
            gate.wait()
            if c.post("/api/run-now").status_code == 200:
                started.append("web")

        def cron():
            gate.wait()
            if scheduler.trigger_run("cron"):
                started.append("cron")

        threads = [threading.Thread(target=t) for t in (click, click, click, cron, cron, cron)]
        [t.start() for t in threads]
        [t.join() for t in threads]
        assert len(started) == 1, started
        assert db.active() == 1


def test_a_database_failure_is_not_reported_as_already_running(web, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("db down")
    monkeypatch.setattr("core.services.run_claim.claim_run", broken, raising=False)
    resp = web.app.test_client().post("/api/run-now")
    assert resp.status_code == 503
    assert "already running" not in resp.get_json()["error"]


# ── 2.2 Limits belong to a person ────────────────────────────────────────────

@pytest.fixture
def limited(db, monkeypatch):
    import ui.app as webapp
    monkeypatch.setattr(webapp, "REQUIRE_AUTH", True)
    monkeypatch.setattr(webapp.limiter, "enabled", True)
    webapp.limiter.reset()

    def visitor(user_id=None):
        c = webapp.app.test_client()
        if user_id:
            with c.session_transaction() as s:
                s["user_id"] = user_id
        return c

    yield visitor
    webapp.limiter.reset()


def _codes(client, path, n):
    return [client.get(path).status_code for _ in range(n)]


def test_one_persons_requests_do_not_use_up_anothers(limited):
    a, b = limited(990001), limited(990002)
    assert _codes(a, "/api/user/api-key", 201)[-1] == 429  # the limit itself still works
    assert b.get("/api/user/api-key").status_code == 200


def test_signed_out_requests_do_not_use_up_a_signed_in_persons(limited):
    _codes(limited(), "/api/user/api-key", 201)
    assert limited(990001).get("/api/user/api-key").status_code == 200


def test_checking_who_is_signed_in_is_never_refused(limited):
    assert set(_codes(limited(), "/api/auth/me", 205)) == {200}


def test_watching_a_contact_search_is_never_refused(limited):
    """The page asks every 1.5 seconds, which is 120 requests in 3 minutes."""
    assert 429 not in _codes(limited(990001), "/api/contact-searches/none", 125)


# ── A run whose server went away is noticed in minutes, not half an hour ─────

def _beat(db, run_id, minutes_ago):
    db.sql("DELETE FROM pipeline_events WHERE run_id = %s AND step = 'heartbeat'", (run_id,))
    db.sql("INSERT INTO pipeline_events (run_id, timestamp, step) VALUES (%s,%s,'heartbeat')",
           (run_id, (datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)).isoformat()))


@pytest.mark.parametrize("trigger", ["scheduled", "cron"])
def test_a_run_whose_server_stopped_frees_the_way_within_minutes(db, web, trigger):
    dead = db.add(minutes_ago=8, triggered_by=trigger)
    db.event(dead, minutes_ago=6)
    _beat(db, dead, minutes_ago=5)
    assert web.app.test_client().post("/api/run-now").status_code == 200
    assert db.status(dead) == "TIMED_OUT"


def test_a_slow_run_that_still_beats_is_never_closed(db, web):
    slow = db.add(minutes_ago=200)
    db.event(slow, minutes_ago=100)
    _beat(db, slow, minutes_ago=1)
    assert web.app.test_client().post("/api/run-now").status_code == 409
    assert db.status(slow) == "running"


def test_a_dead_run_from_a_machine_on_indian_time_does_not_block_for_hours(db, web):
    """Its start was saved without a time zone, so a server on UTC reads it as 5.5 hours from now."""
    dead = db.add(minutes_ago=-(5 * 60 + 30) + 40)
    assert web.app.test_client().post("/api/run-now").status_code == 200
    assert db.status(dead) == "TIMED_OUT"


def test_a_started_run_beats_until_it_ends_and_its_log_hides_it(db):
    from core.services import run_claim
    run_id = f"ub-{uuid.uuid4().hex[:8]}"
    beats = lambda: [r[0] for r in db.sql(
        "SELECT timestamp FROM pipeline_events WHERE run_id = %s AND step = 'heartbeat'", (run_id,), fetch=True)]
    assert run_claim.claim_run(run_id, "scheduled")
    first = beats()
    assert len(first) == 1
    with run_claim.beating(run_id, every=0.05):
        for _ in range(100):
            if beats() != first:
                break
            threading.Event().wait(0.05)
        assert len(beats()) == 1 and beats() != first
        assert dbc._db_instance.get_pipeline_events(run_id) == []
    last = beats()
    threading.Event().wait(0.3)
    assert beats() == last


def test_the_refusal_says_what_is_running_and_since_when(db, web):
    run = db.add(minutes_ago=3, triggered_by="cron", status="RUNNING", naive=False)
    body = web.app.test_client().post("/api/run-now").get_json()
    assert "already running" in body["error"]
    assert "scheduled run" in body["error"] and "3 minutes ago" in body["error"]
    assert body["run_id"] == run  # scheduled runs save their steps too, so there is a log to open


def test_the_refusal_points_to_a_run_started_in_the_app(db, web):
    mine = db.add(minutes_ago=1)
    body = web.app.test_client().post("/api/run-now").get_json()
    assert "started in the app" in body["error"] and "scheduled run" not in body["error"]
    assert body["run_id"] == mine
