"""Run page after a backend restart: the SSE stream replays the saved run.

When a run's live queue is gone (backend restarted, or the stream was already
consumed), /api/pipeline/stream/<run_id> must replay the run's saved
pipeline_events and close with an event carrying the real run_log status,
instead of "Run not found". Uses the isolated TEST database only.
"""
import json
import uuid

import pytest

from tests.conftest import require_isolated_test_db


def _stream(appmod, run_id):
    resp = appmod.app.test_client().get(f"/api/pipeline/stream/{run_id}")
    body = resp.get_data(as_text=True)
    return [json.loads(line[len("data: "):]) for line in body.splitlines() if line.startswith("data: ")]


@pytest.fixture
def saved_db(monkeypatch):
    client = require_isolated_test_db()
    import ui.app as appmod
    monkeypatch.setattr(appmod, "get_db", lambda: client)
    appmod._pipeline_queues.clear()          # what a restart leaves behind
    made = []
    yield client, appmod, made
    conn = client._conn()
    try:
        with conn.cursor() as cur:
            for rid in made:
                cur.execute("DELETE FROM pipeline_events WHERE run_id = %s", (rid,))
                cur.execute("DELETE FROM run_log WHERE run_id = %s", (rid,))
        conn.commit()
    finally:
        client._put_conn(conn)


def _save_run(client, made, *, status, events, summary=None, error_summary=None, jobs_found=0):
    rid = f"replay-{uuid.uuid4().hex[:8]}"
    made.append(rid)
    client.start_run_log(rid, "manual")
    for step, msg, pct in events:
        client.save_pipeline_event(rid, {"timestamp": "2026-12-22T10:00:00", "agent": "orchestrator",
                                         "step": step, "status": "running", "message": msg, "pct": pct})
    fields = {"status": status, "jobs_found": jobs_found}
    if error_summary:
        fields["error_summary"] = error_summary
    client.update_run_log(rid, summary=summary, **fields)
    return rid


def test_finished_run_replays_saved_events_and_real_status(saved_db):
    client, appmod, made = saved_db
    rid = _save_run(client, made, status="completed_with_fallback", jobs_found=4782,
                    summary={"jobs_found": 4782, "jobs_inserted": 150, "status": "completed_with_fallback"},
                    events=[("init", "Initializing pipeline...", 5),
                            ("discover", "Searching for jobs...", 10),
                            ("discover_done", "Found 4782 jobs", 30),
                            ("done", "Pipeline complete!", 100)])
    evs = _stream(appmod, rid)
    assert [e["msg"] for e in evs[:3]] == ["Initializing pipeline...", "Searching for jobs...", "Found 4782 jobs"]
    assert all(e["replay"] for e in evs)
    final = evs[-1]
    assert final["step"] == "done" and final["status"] == "completed_with_fallback"
    assert final["results"]["jobs_found"] == 4782 and final["results"]["jobs_inserted"] == 150
    assert sum(1 for e in evs if e["step"] == "done") == 1      # saved done is not doubled


def test_failed_run_closes_with_its_saved_error(saved_db):
    client, appmod, made = saved_db
    rid = _save_run(client, made, status="failed", error_summary="Interrupted: backend restarted",
                    events=[("init", "Initializing pipeline...", 5)])
    evs = _stream(appmod, rid)
    assert evs[0]["msg"] == "Initializing pipeline..."
    assert evs[-1]["step"] == "error" and evs[-1]["msg"] == "Interrupted: backend restarted"


def test_unknown_run_still_reports_not_found(saved_db):
    _client, appmod, _made = saved_db
    evs = _stream(appmod, f"nope-{uuid.uuid4().hex[:8]}")
    assert len(evs) == 1 and evs[0]["step"] == "error" and evs[0]["msg"] == "Run not found"
