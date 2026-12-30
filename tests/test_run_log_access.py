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


# ── lists of runs ────────────────────────────────────────────────────────────

LISTS = ["/api/logs", "/api/scheduler/runs", "/api/scheduler/status"]


@pytest.fixture
def lists(web):
    """The starter's run, then a newer one nobody started: the two newest runs saved."""
    web.db._disk_invalidate("recent_run_logs")
    web.mine, web.scheduled = finished_run(web, web.starter), finished_run(web, None, triggered_by="cron")
    for rid, started in ((web.mine, "9998"), (web.scheduled, "9999")):
        web.sql("UPDATE run_log SET status = 'SUCCEEDED', started_at = %s, error_summary = %s WHERE run_id = %s",
                (started, SECRET, rid))
    yield web
    web.db._disk_invalidate("recent_run_logs")


def listed(c, path):
    r = c.get(path)
    assert r.status_code == 200
    body = r.get_json()
    return body["runs"] if "runs" in body else [body["last_run"]] if body["last_run"] else []


def ids(runs):
    return [r["run_id"] for r in runs]


@pytest.mark.parametrize("path", LISTS)
def test_another_account_is_not_shown_the_run(lists, path):
    assert listed(client(lists, lists.other), path) == []


@pytest.mark.parametrize("path", LISTS)
def test_the_starter_is_shown_only_their_own_run(lists, path):
    assert ids(listed(client(lists, lists.starter), path)) == [lists.mine]


@pytest.mark.parametrize("path", LISTS)
def test_the_owner_is_shown_every_run(lists, path):
    newest = [lists.scheduled, lists.mine]
    assert ids(listed(client(lists, lists.owner), path))[:2] == newest[:1 if "status" in path else 2]


@pytest.mark.parametrize("path", LISTS)
def test_a_local_install_is_shown_every_run(lists, monkeypatch, path):
    monkeypatch.setattr(lists, "REQUIRE_AUTH", False)
    newest = [lists.scheduled, lists.mine]
    assert ids(listed(client(lists), path))[:2] == newest[:1 if "status" in path else 2]


@pytest.mark.parametrize("path", LISTS)
def test_a_signed_out_visitor_is_shown_no_list(lists, path):
    assert client(lists).get(path).status_code == 401


def test_one_accounts_saved_list_is_not_served_to_another(lists):
    """/api/logs keeps the full list on disk for five minutes."""
    see = lambda who: ids(listed(client(lists, who), "/api/logs"))
    everything = see(lists.owner)
    assert see(lists.other) == [] and see(lists.starter) == [lists.mine]
    lists.db._disk_invalidate("recent_run_logs")
    assert see(lists.starter) == [lists.mine]  # read first this time
    assert see(lists.owner) == everything


def test_analytics_counts_only_the_runs_an_account_may_see(lists):
    total = lambda who: client(lists, who).get("/api/analytics").get_json()["analytics"]["total_runs"]
    assert (total(lists.other), total(lists.starter)) == (0, 1)
    assert total(lists.owner) >= 2


@pytest.mark.parametrize("path", LISTS)
def test_before_the_migration_only_the_owner_is_shown_runs(lists, path):
    lists.sql("ALTER TABLE run_log RENAME COLUMN user_id TO user_id_away")
    try:
        assert listed(client(lists, lists.starter), path) == []
        assert ids(listed(client(lists, lists.owner), path))[0] == lists.scheduled
        assert client(lists, lists.starter).get("/api/analytics").get_json()["analytics"]["total_runs"] == 0
    finally:
        lists.sql("ALTER TABLE run_log RENAME COLUMN user_id_away TO user_id")


@pytest.mark.parametrize("path", LISTS)
def test_run_lists_do_not_name_the_account(lists, path):
    runs = listed(client(lists, lists.owner), path)
    assert runs and not any("user_id" in r for r in runs)
