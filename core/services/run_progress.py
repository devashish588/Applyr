"""What a discovery run is doing, for the app to show while it happens.

A run can be working in this process, in a GitHub job, or in a server that has
since restarted, so the database is the one place to read it from: every run
saves its steps to pipeline_events as it goes, and snapshot() returns those saved
after the last one the caller has seen.
"""
from __future__ import annotations

import json
import logging
from datetime import datetime, timezone

from psycopg2.extras import RealDictCursor

from core.services import run_claim

logger = logging.getLogger(__name__)

_ENDED = ("done", "error", "blocked", "timeout")  # a run's outcome is read from run_log, never from these


def save_event(run_id: str, step: str, msg: str, agent: str = "", status: str = "running", pct=None, **_extra) -> None:
    """Orchestrator callback for runs outside the web app. A step that can't be saved never stops the run."""
    from db.db_client import get_db
    try:
        get_db().save_pipeline_event(run_id, {
            "timestamp": datetime.now(timezone.utc).isoformat(), "agent": agent, "step": step,
            "status": status, "message": msg, "pct": pct})
    except Exception as e:
        logger.warning("Could not save a step of run %s: %s", run_id, type(e).__name__)


def _n(count, one: str, many: str | None = None) -> str:
    return f"{count:,} {one if count == 1 else many or one + 's'}"


def finish_text(results: dict, status: str = "") -> str:
    """One sentence on how a finished run went."""
    found, fits = results.get("jobs_inserted"), results.get("good_matches")
    if found is None:
        found = results.get("jobs_filtered")
    new = results.get("jobs_saved_unscored", 0 if "jobs_inserted" in results else found)  # those your rules let through
    if found is None:
        text = "Finished"
    elif not found:
        text = "Finished: no new jobs this time"
    elif not new:
        text = f"Finished: {_n(found, 'new job')}, none of them right for your job preferences"
    else:
        text = f"Finished: {_n(new, 'new job')} for you"
        if found > new:
            text += f" (out of {found:,} new ones)"
        if fits:
            text += f", {fits:,} of the jobs scored fit{'s' if fits == 1 else ''} you"
    people = results.get("contacts_found")
    if isinstance(people, int) and people:
        text += f", and {_n(people, 'hiring contact')} found"
    return text + ("; some steps had problems" if status.lower() == "partial" else "") + "."


def _utc(stamp) -> str | None:
    try:
        return datetime.fromisoformat(str(stamp)).astimezone(timezone.utc).isoformat()
    except ValueError:
        return None


def snapshot(run_id: str | None, after: int, may_read, final_event) -> dict:
    """The run to show and its steps saved after `after`.

    With a run_id, that run; without one, the run in progress, if any. `may_read(run_id)`
    decides who may see it. `final_event(row)` builds the closing step of a finished run.
    """
    from core.services.application_service import _conn
    conn = _conn()
    try:
        with conn.cursor() as cur:
            # A run whose process died must not look busy for ever.
            run_claim.expire_dead_runs(cur)
        conn.commit()
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            if run_id:
                cur.execute("SELECT * FROM run_log WHERE run_id = %s", (run_id,))
            else:
                cur.execute("SELECT * FROM run_log WHERE LOWER(status) = 'running' ORDER BY id DESC LIMIT 1")
            run = cur.fetchone()
            if not run or not may_read(run["run_id"]):
                return {"run": None, "events": [], "final": None}
            cur.execute("SELECT id, step, message, pct, agent, status, timestamp FROM pipeline_events "
                        "WHERE run_id = %s AND id > %s AND step IS DISTINCT FROM %s ORDER BY id",
                        (run["run_id"], after, run_claim.HEARTBEAT))
            events = [{"id": e["id"], "step": e["step"] or "", "msg": e["message"] or "", "pct": e["pct"] or 0,
                       "agent": e["agent"] or "", "status": e["status"] or "", "timestamp": _utc(e["timestamp"])}
                      for e in cur.fetchall() if e["step"] not in _ENDED]
    finally:
        conn.close()
    running = (run["status"] or "").lower() == "running"
    age = run_claim._age(run["started_at"])
    return {
        "run": {"run_id": run["run_id"], "running": running, "scheduled": run["triggered_by"] in ("cron", "scheduler"),
                "elapsed_seconds": max(0, int(age.total_seconds())) if age is not None else None},
        "events": events,
        "final": None if running else final_event(dict(run)),
    }


def summary_of(run: dict) -> dict:
    try:
        parsed = json.loads(run.get("summary_json") or "{}")
        return parsed if isinstance(parsed, dict) else {}
    except (TypeError, ValueError):
        return {}
