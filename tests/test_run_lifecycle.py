"""
Phase 37 — run-now terminal safety + stuck-run recovery.

Covers: success/known-failure terminal persistence, unexpected worker
exception closure (no orphan), terminal-persistence failure safety
(no recursion/crash), status recovery matrix (lowercase/uppercase/age/
terminal states), terminal failure event with finite pct.

Hermetic: Orchestrator/DB/lock all mocked or TEST-isolated. NEVER production.
"""
import queue
import time

import pytest
from unittest.mock import patch, MagicMock


def _completed_results():
    return {"jobs_found": 3, "jobs_filtered": 2, "jobs_applied": 1, "emails_sent": 0,
            "errors": [], "status": "completed", "applications": []}


def _failed_results():
    return {"jobs_found": 0, "jobs_filtered": 0, "jobs_applied": 0, "emails_sent": 0,
            "errors": ["boom"], "status": "failed", "applications": []}


def _mock_orch(monkeypatch, run_side_effect=None, run_return=None, blocked=False):
    import pipeline.orchestrator as po
    inst = MagicMock()
    inst.resume_blocked = blocked
    inst.resume_block_reason = "no resume" if blocked else None
    inst.parsed_resume = None
    if run_side_effect is not None:
        inst.run_full_pipeline.side_effect = run_side_effect
    else:
        inst.run_full_pipeline.return_value = run_return
    inst.save_run_summary = MagicMock()
    monkeypatch.setattr(po, "Orchestrator", MagicMock(return_value=inst))
    return inst


def _mock_db(monkeypatch, update_side_effect=None):
    import ui.app as appmod
    db = MagicMock()
    if update_side_effect is not None:
        db.update_run_log.side_effect = update_side_effect
    monkeypatch.setattr(appmod, "get_db", MagicMock(return_value=db))
    monkeypatch.setattr(appmod, "_release_pipeline_lock", MagicMock())
    return db


def _drain(q, timeout=10):
    """Collect queued SSE events until a terminal step or timeout."""
    import queue as _q
    out = []
    end = time.time() + timeout
    while time.time() < end:
        try:
            ev = q.get(timeout=0.5)
            out.append(ev)
            if ev.get("step") in ("done", "error", "blocked", "timeout"):
                break
        except _q.Empty:
            continue
    return out


# A. success path terminates normally
def test_success_terminal_persisted(monkeypatch):
    import ui.app as appmod
    _mock_orch(monkeypatch, run_return=_completed_results())
    db = _mock_db(monkeypatch)
    q = queue.Queue()
    appmod._pipeline_queues["t-success"] = q
    try:
        closed = appmod._execute_pipeline_run("t-success", q)
    finally:
        appmod._pipeline_queues.pop("t-success", None)
    assert closed is True
    assert db.update_run_log.call_count == 1
    _, kwargs = db.update_run_log.call_args
    assert kwargs["status"] == "completed"
    assert kwargs["jobs_found"] == 3
    evs = _drain(q)
    assert evs and evs[-1]["step"] == "done" and evs[-1]["pct"] == 100


# B. known failure persists terminal failed state
def test_known_failure_terminal_persisted(monkeypatch):
    import ui.app as appmod
    _mock_orch(monkeypatch, run_return=_failed_results())
    db = _mock_db(monkeypatch)
    q = queue.Queue()
    appmod._pipeline_queues["t-failed"] = q
    try:
        assert appmod._execute_pipeline_run("t-failed", q) is True
    finally:
        appmod._pipeline_queues.pop("t-failed", None)
    _, kwargs = db.update_run_log.call_args
    assert kwargs["status"] == "failed"
    evs = _drain(q)
    assert evs[-1]["step"] == "done"  # orchestrator-owned terminal event


# C. unexpected worker exception -> terminal failed, finished via update, error event
def test_worker_exception_closes_run(monkeypatch):
    import ui.app as appmod
    _mock_orch(monkeypatch, run_side_effect=RuntimeError("dedup exploded"))
    db = _mock_db(monkeypatch)
    appmod._run_pipeline_thread("t-exc")
    # wait for the daemon worker's terminal event through the real queue
    q = appmod._pipeline_queues["t-exc"]
    evs = _drain(q)
    assert any(e.get("step") == "error" for e in evs), "SSE error event missing"
    err_ev = next(e for e in evs if e.get("step") == "error")
    assert isinstance(err_ev.get("pct"), int) and 0 <= err_ev["pct"] <= 100
    assert db.update_run_log.call_count == 1
    _, kwargs = db.update_run_log.call_args
    assert kwargs["status"] == "failed"
    assert kwargs["errors_count"] == 1
    assert "dedup exploded" in (kwargs.get("error_summary") or "")
    # finished_at is set by the real update_run_log implementation contract;
    # here assert the close path was taken exactly once (no retry loop)
    assert "failed" in str(kwargs.get("summary", {}))


# D. terminal persistence failure: no crash, no recursion, error still observable
def test_terminal_persistence_failure_safe(monkeypatch):
    import ui.app as appmod
    _mock_orch(monkeypatch, run_side_effect=RuntimeError("worker boom"))
    db = _mock_db(monkeypatch, update_side_effect=RuntimeError("db down"))
    assert appmod._close_run_terminal("t-x", status="failed") is False
    appmod._run_pipeline_thread("t-dbfail")
    q = appmod._pipeline_queues["t-dbfail"]
    evs = _drain(q)
    assert any(e.get("step") == "error" for e in evs), "original failure hidden"
    # update attempted (best effort) but worker survived its own reporting failure
    assert db.update_run_log.call_count >= 1


# E. recovery matrix on isolated TEST DB (fail-closed, never production)
def test_recovery_matrix():
    from tests.conftest import require_isolated_test_db
    from core.services.scheduler_service import SchedulerService
    client = require_isolated_test_db()
    conn = client._conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT EXISTS (SELECT FROM information_schema.tables WHERE table_name='run_log')")
            had = cur.fetchone()[0]
        conn.commit()
        if not had:
            c2 = client._conn()
            try:
                with c2.cursor() as cur:
                    cur.execute("CREATE TABLE run_log (run_id TEXT PRIMARY KEY, status TEXT, started_at TEXT, finished_at TEXT, error_summary TEXT)")
                c2.commit()
            finally:
                client._put_conn(c2)
        import uuid
        rid_old = f"rec-old-{uuid.uuid4().hex[:6]}"
        rid_up = f"rec-up-{uuid.uuid4().hex[:6]}"
        rid_new = f"rec-new-{uuid.uuid4().hex[:6]}"
        rid_done = f"rec-done-{uuid.uuid4().hex[:6]}"
        rid_fail = f"rec-fail-{uuid.uuid4().hex[:6]}"
        c3 = client._conn()
        try:
            with c3.cursor() as cur:
                # NOTE: timestamps use ISO T-format, matching the persisted
                # representation actually written by start_run_log/scheduler
                # _now (lexicographic comparison requires consistent format).
                from datetime import datetime, timezone
                now_iso = datetime.now(timezone.utc).isoformat()
                cur.execute("INSERT INTO run_log (run_id, status, started_at) VALUES (%s,'running','2020-01-01T00:00:00+00:00')", (rid_old,))
                cur.execute("INSERT INTO run_log (run_id, status, started_at) VALUES (%s,'RUNNING','2020-01-01T00:00:00+00:00')", (rid_up,))
                cur.execute("INSERT INTO run_log (run_id, status, started_at) VALUES (%s,'running',%s)", (rid_new, now_iso))
                cur.execute("INSERT INTO run_log (run_id, status, started_at, finished_at) VALUES (%s,'completed','2020-01-01T00:00:00+00:00','2020-01-01T01:00:00+00:00')", (rid_done,))
                cur.execute("INSERT INTO run_log (run_id, status, started_at, finished_at) VALUES (%s,'failed','2020-01-01T00:00:00+00:00','2020-01-01T01:00:00+00:00')", (rid_fail,))
            c3.commit()
        finally:
            client._put_conn(c3)
        SchedulerService()._recover_stuck_runs()
        c4 = client._conn()
        try:
            with c4.cursor() as cur:
                cur.execute("SELECT run_id, status, finished_at IS NOT NULL AS fin FROM run_log WHERE run_id LIKE 'rec-%'")
                got = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
            c4.commit()
        finally:
            client._put_conn(c4)
        assert got[rid_old][0] == "TIMED_OUT" and got[rid_old][1] is True
        assert got[rid_up][0] == "TIMED_OUT" and got[rid_up][1] is True
        assert got[rid_new][0] == "running" and got[rid_new][1] is False
        assert got[rid_done][0] == "completed"
        assert got[rid_fail][0] == "failed"
    finally:
        cc = client._conn()
        try:
            with cc.cursor() as cur:
                cur.execute("DELETE FROM run_log WHERE run_id LIKE 'rec-%'")
            cc.commit()
        finally:
            client._put_conn(cc)
        if not had:
            cc2 = client._conn()
            try:
                with cc2.cursor() as cur:
                    cur.execute("DROP TABLE IF EXISTS run_log")
                cc2.commit()
            finally:
                client._put_conn(cc2)


# G. BaseException path still closes the run (finally guard)
def test_base_exception_closes_run(monkeypatch):
    import ui.app as appmod
    _mock_orch(monkeypatch, run_side_effect=KeyboardInterrupt())
    db = _mock_db(monkeypatch)
    appmod._run_pipeline_thread("t-kbi")
    q = appmod._pipeline_queues["t-kbi"]
    _drain(q)  # worker must terminate (no hang)
    assert db.update_run_log.call_count == 1
    _, kwargs = db.update_run_log.call_args
    assert kwargs["status"] == "failed"
