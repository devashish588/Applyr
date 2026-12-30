"""A run's log is read by the account that started the run, or by the owner.

The log names the companies and roles a run looked at for someone, and its last
event carries the run's results. Runs nobody started (scheduled ones, and runs
saved before run_log.user_id existed) are the owner's.
"""
import json
import queue
import uuid

import pytest

from core.ai import keys as ai_keys
from core.services import run_claim
from tests.conftest import require_isolated_test_db

SECRET = "Evaluating Private Role at Private Co"


@pytest.fixture
def web(monkeypatch):
    db = require_isolated_test_db()
    import ui.app as webapp
    monkeypatch.setattr(webapp, "get_db", lambda: db)
    monkeypatch.setattr(webapp.limiter, "enabled", False)
    monkeypatch.setattr(webapp, "REQUIRE_AUTH", True)

    def sql(q, args=(), fetch=False):
        conn = db._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(q, args)
                out = cur.fetchall() if fetch else None
            conn.commit()
            return out
        except Exception:
            conn.rollback()
            raise
        finally:
            db._put_conn(conn)

    tag = uuid.uuid4().hex[:8]
    # ids below every existing account, so "owner" is the oldest whatever else is in the database
    low = min(0, sql("SELECT COALESCE(MIN(id), 0) FROM users", fetch=True)[0][0])
    webapp.owner, webapp.starter, webapp.other = low - 3, low - 2, low - 1
    for uid in (webapp.owner, webapp.starter, webapp.other):
        sql("INSERT INTO users (id, google_sub, email, name) VALUES (%s,%s,%s,'T')",
            (uid, f"{tag}{uid}", f"{tag}{uid}@example.test"))
    sql("UPDATE run_log SET status = 'failed' WHERE LOWER(status) = 'running'")  # so a claim can win
    webapp.sql, webapp.db, webapp.runs = sql, db, []
    yield webapp
    for rid in webapp.runs:
        webapp._pipeline_queues.pop(rid, None)
        sql("DELETE FROM pipeline_events WHERE run_id = %s", (rid,))
        sql("DELETE FROM run_log WHERE run_id = %s", (rid,))
    sql("DELETE FROM users WHERE google_sub LIKE %s", (f"{tag}%",))


def client(web, user_id=None):
    c = web.app.test_client()
    if user_id is not None:
        with c.session_transaction() as s:
            s["user_id"] = user_id
    return c


def finished_run(web, user_id, triggered_by="paste"):
    """A run claimed the way the app claims it, with one saved event, now over."""
    rid = f"log-{uuid.uuid4().hex[:8]}"
    web.runs.append(rid)
    with ai_keys.acting_as(user_id):
        assert run_claim.claim_run(rid, triggered_by)
    web.db.save_pipeline_event(rid, {"timestamp": "2026-12-30T10:00:00", "agent": "fit_scorer",
                                     "step": "process_job", "message": SECRET, "pct": 50})
    web.db.update_run_log(rid, status="completed", summary={"jobs_found": 7})
    return rid


def read_log(c, rid):
    r = c.get(f"/api/pipeline/logs/{rid}")
    return r.status_code, r.get_data(as_text=True)


def read_stream(c, rid):
    body = c.get(f"/api/pipeline/stream/{rid}").get_data(as_text=True)
    return [json.loads(line[6:]) for line in body.splitlines() if line.startswith("data: ")]


NOT_FOUND = [{"step": "error", "msg": "Run not found", "pct": 0, "status": "error"}]


# ── who may read ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("who", ["starter", "owner"])
def test_the_starter_and_the_owner_read_a_run(web, who):
    rid = finished_run(web, web.starter)
    c = client(web, getattr(web, who))
    status, body = read_log(c, rid)
    assert status == 200 and SECRET in body
    events = read_stream(c, rid)
    assert events[0]["msg"] == SECRET
    assert events[-1]["step"] == "done" and events[-1]["results"]["jobs_found"] == 7


def test_another_account_cannot_read_the_log(web):
    rid = finished_run(web, web.starter)
    status, body = read_log(client(web, web.other), rid)
    assert status == 404 and SECRET not in body


def test_another_account_cannot_read_the_stream(web):
    rid = finished_run(web, web.starter)
    assert read_stream(client(web, web.other), rid) == NOT_FOUND


def test_another_account_cannot_tell_a_real_run_from_a_made_up_one(web):
    c = client(web, web.other)
    rid = finished_run(web, web.starter)
    assert read_log(c, rid) == read_log(c, "no-such-run")
    assert read_stream(c, rid) == read_stream(c, "no-such-run")


def test_another_account_cannot_take_events_from_a_live_run(web):
    rid = finished_run(web, web.starter)
    q = web._pipeline_queues[rid] = queue.Queue()
    q.put({"step": "done", "msg": SECRET, "pct": 100})
    assert read_stream(client(web, web.other), rid) == NOT_FOUND
    assert q.qsize() == 1  # still there for the starter
    assert read_stream(client(web, web.starter), rid)[-1]["msg"] == SECRET


def test_a_scheduled_run_is_the_owners(web):
    rid = finished_run(web, None, triggered_by="cron")
    assert SECRET in read_log(client(web, web.owner), rid)[1]
    assert read_stream(client(web, web.owner), rid)[0]["msg"] == SECRET
    assert read_log(client(web, web.other), rid)[0] == 404
    assert read_stream(client(web, web.other), rid) == NOT_FOUND


def test_a_local_install_without_sign_in_works_as_before(web, monkeypatch):
    monkeypatch.setattr(web, "REQUIRE_AUTH", False)
    rid = finished_run(web, None)
    c = client(web)
    assert SECRET in read_log(c, rid)[1]
    assert read_stream(c, rid)[0]["msg"] == SECRET
    assert read_log(c, "no-such-run")[0] == 200


def test_signed_out_is_refused(web):
    rid = finished_run(web, web.starter)
    assert client(web).get(f"/api/pipeline/logs/{rid}").status_code == 401
    assert client(web).get(f"/api/pipeline/stream/{rid}").status_code == 401


# ── who started it ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("path,body", [("/api/run-now", None), ("/api/paste-jd", {"jd_text": "x" * 40})])
def test_starting_a_run_records_the_account(web, monkeypatch, path, body):
    monkeypatch.setattr(web, "_run_pipeline_thread", lambda *a, **k: None)  # no real discovery
    rid = client(web, web.starter).post(path, json=body).get_json()["run_id"]
    web.runs.append(rid)
    assert web.db.get_run_log(rid)["user_id"] == web.starter


def test_the_summary_row_a_run_writes_itself_records_the_account(web):
    """Runs started through the scheduler save their results under a second id."""
    rid = f"log-{uuid.uuid4().hex[:8]}"
    web.runs.append(rid)
    with ai_keys.acting_as(web.starter):
        web.db.start_run_log(rid, "manual")
    assert web.db.get_run_log(rid)["user_id"] == web.starter


def test_a_run_still_starts_before_the_migration(web):
    """Without run_log.user_id a run starts as before, and only the owner reads its log."""
    web.sql("ALTER TABLE run_log RENAME COLUMN user_id TO user_id_away")
    try:
        rid = finished_run(web, web.starter)
        assert SECRET in read_log(client(web, web.owner), rid)[1]
        assert read_log(client(web, web.starter), rid)[0] == 404
    finally:
        web.sql("ALTER TABLE run_log RENAME COLUMN user_id_away TO user_id")


def test_run_lists_do_not_name_the_account(web):
    """/api/logs and /api/scheduler/* show every account the same rows."""
    from core.services.scheduler_service import SchedulerService
    rid = finished_run(web, web.starter)
    web.sql("UPDATE run_log SET status = 'SUCCEEDED', started_at = '9999' WHERE run_id = %s", (rid,))
    web.db._disk_invalidate("recent_run_logs")
    svc = SchedulerService()
    rows = [web.db.get_recent_run_logs(limit=1)[0], svc.get_run_history(limit=1)[0], svc._get_last_run()]
    web.db._disk_invalidate("recent_run_logs")
    assert [r["run_id"] for r in rows] == [rid] * 3
    assert not any("user_id" in r for r in rows)
