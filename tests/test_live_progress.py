"""A run is visible while it works, wherever it works, and dates ahead show on the For you page."""
import uuid
from datetime import date, datetime, timedelta, timezone

import pytest

import db.db_client as dbc
from core.services import coming_up, run_claim, run_progress
from tests.conftest import require_isolated_test_db


@pytest.fixture
def db(monkeypatch):
    client = require_isolated_test_db()
    monkeypatch.setattr(dbc, "_db_instance", client)

    def sql(query, args=(), fetch=False):
        conn = client._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(query, args)
                rows = cur.fetchall() if fetch else None
            conn.commit()
            return rows
        finally:
            client._put_conn(conn)

    def clear():
        sql("DELETE FROM pipeline_events WHERE run_id LIKE 'lp-%%'")
        sql("DELETE FROM run_log WHERE LOWER(status) = 'running' OR run_id LIKE 'lp-%%'")
    clear()
    client.sql = sql
    yield client
    clear()


@pytest.fixture
def http(db):
    import ui.app as webapp
    return webapp.app.test_client()


def start(triggered_by="cron"):
    run_id = f"lp-{uuid.uuid4().hex[:8]}"
    assert run_claim.claim_run(run_id, triggered_by, status="RUNNING")
    return run_id


def test_a_scheduled_runs_steps_show_while_it_works(db, http):
    run_id = start()
    run_progress.save_event(run_id, "source_start", "Reading Hirastra (1 of 12)", agent="web_research", pct=20, host="x")
    first = http.get("/api/pipeline/progress").get_json()
    assert first["run"]["run_id"] == run_id and first["run"]["running"] and first["run"]["scheduled"]
    assert [(e["msg"], e["pct"]) for e in first["events"]] == [("Reading Hirastra (1 of 12)", 20)]
    assert first["final"] is None and first["run"]["elapsed_seconds"] < 60

    run_progress.save_event(run_id, "source_done", "Hirastra: 141 jobs", pct=22)
    later = http.get(f"/api/pipeline/progress?run_id={run_id}&after={first['events'][-1]['id']}").get_json()
    assert [e["msg"] for e in later["events"]] == ["Hirastra: 141 jobs"]  # only what is new


def test_the_outcome_comes_when_the_run_ends(db, http):
    run_id = start()
    db.update_run_log(run_id, status="SUCCEEDED", jobs_found=300,
                      summary={"jobs_inserted": 90, "jobs_saved_unscored": 30, "good_matches": 12, "contacts_found": 1})
    out = http.get(f"/api/pipeline/progress?run_id={run_id}").get_json()
    assert out["run"]["running"] is False and out["final"]["step"] == "done" and out["final"]["pct"] == 100
    assert out["final"]["msg"] == ("Finished: 30 new jobs for you (out of 90 new ones), 12 of the jobs scored fit you, "
                                   "and 1 hiring contact found.")
    assert http.get("/api/pipeline/progress").get_json()["run"] is None


def test_a_run_whose_process_died_stops_looking_busy(db, http):
    run_id = start()
    db.sql("UPDATE pipeline_events SET timestamp = %s WHERE run_id = %s",
           ((datetime.now(timezone.utc) - timedelta(minutes=9)).isoformat(), run_id))
    assert http.get("/api/pipeline/progress").get_json()["run"] is None
    assert http.get(f"/api/pipeline/progress?run_id={run_id}").get_json()["final"]["step"] == "error"


def test_someone_elses_run_stays_private(db, http, monkeypatch):
    import ui.app as webapp
    run_id = start()
    monkeypatch.setattr(webapp, "_may_read_run", lambda _id: False)
    for url in ("/api/pipeline/progress", f"/api/pipeline/progress?run_id={run_id}"):
        assert http.get(url).get_json() == {"run": None, "events": [], "final": None}


def test_watching_a_run_is_not_rate_limited(http):
    assert {http.get("/api/pipeline/progress").status_code for _ in range(220)} == {200}


def test_a_step_that_cannot_be_saved_does_not_stop_the_run(monkeypatch):
    def broken():
        raise RuntimeError("database down")
    monkeypatch.setattr(dbc, "get_db", broken)
    run_progress.save_event("lp-x", "discover", "Searching")


def test_scheduled_runs_save_their_steps_under_their_own_id(db, monkeypatch):
    from core.services.scheduler_service import SchedulerService
    made = {}

    class FakeRun:
        def __init__(self, run_id=None, event_callback=None):
            made["id"], self.say = run_id, event_callback

        def run_full_pipeline(self, triggered_by):
            self.say(made["id"], "discover", "Searching for jobs", agent="web_research", status="running", pct=4)
            return {"jobs_found": 1}
    monkeypatch.setattr("pipeline.orchestrator.Orchestrator", FakeRun)
    run_id = start()
    SchedulerService()._execute_manual_run(run_id, "cron")
    assert made["id"] == run_id
    assert [e["message"] for e in db.get_pipeline_events(run_id)] == ["Searching for jobs"]
    assert db.get_run_log(run_id)["status"] == "SUCCEEDED"


def test_the_bar_never_goes_back():
    from pipeline.orchestrator import Orchestrator
    seen, run = [], Orchestrator.__new__(Orchestrator)
    run.run_id, run.event_callback = "x", lambda *a, pct, **k: seen.append(pct)
    for extra in ({"pct": 20}, {}, {"pct": 10}, {"pct": 54}):
        run._emit("s", "m", **extra)
    assert seen == [20, 20, 20, 54]


@pytest.mark.parametrize("results, text", [
    ({}, "Finished."),
    ({"jobs_inserted": 0}, "Finished: no new jobs this time."),
    ({"jobs_inserted": 1}, "Finished: 1 new job, none of them right for your job preferences."),
    ({"jobs_inserted": 1, "jobs_saved_unscored": 1, "good_matches": 1}, "Finished: 1 new job for you, 1 of the jobs scored fits you."),
])
def test_finish_text(results, text):
    assert run_progress.finish_text(results) == text


def test_walk_ins_and_interviews_ahead_are_listed_soonest_first(db, http):
    today = datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
    say = lambda n: (today + timedelta(days=n)).strftime("%d %B %Y")
    tag = uuid.uuid4().hex[:6]
    for when in (say(5), say(1), say(-3)):
        db.sql("INSERT INTO jobs (title, company, url, source, location, jd_text, scraped_at) VALUES "
               "('Python Developer (walk-in)', %s, %s, 'walk_in', 'Pune', %s, %s)",
               (f"Co{tag}", f"post-{uuid.uuid4().hex}", f"Walk-in interview on {when}", datetime.now().isoformat()))
    try:
        mine = [w for w in http.get("/api/coming-up").get_json()["walk_ins"] if w["company"] == f"Co{tag}"]
        assert [date.fromisoformat(w["on"]) - today for w in mine] == [timedelta(1), timedelta(5)]

        job = db.sql("SELECT id FROM jobs WHERE company = %s LIMIT 1", (f"Co{tag}",), fetch=True)[0][0]
        now = datetime.now().isoformat()
        app_id = db.sql("INSERT INTO applications (job_id, current_state, attempt_number, created_at, last_state_change_at) "
                        "VALUES (%s,'DISCOVERED',1,%s,%s) RETURNING id", (job, now, now), fetch=True)[0][0]
        for n in (2, -2):
            db.sql("INSERT INTO interviews (application_id, stage, scheduled_at, created_at, updated_at) VALUES (%s,'TECHNICAL',%s,%s,%s)",
                   (app_id, (datetime.now() + timedelta(days=n)).isoformat(), now, now))
        ahead = [i for i in coming_up.upcoming(None)["interviews"] if i["application_id"] == app_id]
        assert len(ahead) == 1 and ahead[0]["company"] == f"Co{tag}"
        assert [i for i in coming_up.upcoming(-1)["interviews"] if i["application_id"] == app_id] == []
    finally:
        db.sql("DELETE FROM applications WHERE job_id IN (SELECT id FROM jobs WHERE company = %s)", (f"Co{tag}",))
        db.sql("DELETE FROM jobs WHERE company = %s", (f"Co{tag}",))


def test_years_read_as_people_write_them():
    from core.services.today_service import why_it_fits
    now = datetime.now(timezone.utc)
    assert "Asks for 1+ year" in why_it_fits({"exp_min_years": 1.0}, None, now)
    assert "Asks for 1.5+ years" in why_it_fits({"exp_min_years": 1.5}, None, now)


def test_best_jobs_are_ranked_again_after_a_run_ends(db, http, monkeypatch):
    import ui.app as webapp
    ranked = []
    monkeypatch.setattr(webapp, "_ranked_feed", lambda *a, **k: (ranked.append(1) or [], 0))
    webapp._TODAY_CACHE.clear()
    http.get("/api/today"), http.get("/api/today")
    assert len(ranked) == 1
    db.update_run_log(start(), status="SUCCEEDED", jobs_found=1)
    http.get("/api/today")
    assert len(ranked) == 2
