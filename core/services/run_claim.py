"""
One discovery run at a time, for the web app and the scheduled runs alike.

The `run_log` row is the claim: a run is active while its row says "running".
claim_run() checks and inserts that row in one transaction, so two starts can
never both win, and any terminal status frees the way for the next run. (A
session advisory lock can't do this job: it goes when its connection closes, and
through Neon's pooler it can also outlive the process that took it.)

A run whose process died never writes a terminal status, so claiming first
closes runs that have gone quiet.
"""
from __future__ import annotations

import logging
import os
from datetime import datetime, timedelta, timezone

import psycopg2

from core.ai import keys as ai_keys

logger = logging.getLogger(__name__)

# Held only for the length of the claim. Not 43, the old session-lock key, which
# may still be held on a pooled connection.
_CLAIM_LOCK_KEY = 44

# Runs from the web app save progress events, so silence means the process died.
QUIET_MINUTES = int(os.getenv("SCHEDULER_STUCK_TIMEOUT_MINUTES", "30"))
# Scheduler and GitHub runs save none. The GitHub job is killed after 75 minutes.
_NO_PROGRESS_TRIGGERS = ("cron", "scheduler", "manual")
NO_PROGRESS_MINUTES = max(QUIET_MINUTES, 75)


def _age(stamp) -> timedelta | None:
    """Time since a saved ISO timestamp. Those without a timezone are this machine's local time."""
    try:
        t = datetime.fromisoformat(str(stamp))
    except ValueError:
        return None
    return datetime.now(timezone.utc) - t.astimezone(timezone.utc)


def _is_dead(triggered_by, started_at, last_event) -> bool:
    limit = NO_PROGRESS_MINUTES if triggered_by in _NO_PROGRESS_TRIGGERS else QUIET_MINUTES
    ages = [a for a in (_age(started_at), _age(last_event)) if a is not None]
    return not ages or min(ages) > timedelta(minutes=limit)


def expire_dead_runs(cur) -> int:
    """Close "running" rows whose process is gone. The caller commits."""
    cur.execute("""SELECT r.run_id, r.triggered_by, r.started_at,
                          (SELECT e.timestamp FROM pipeline_events e WHERE e.run_id = r.run_id ORDER BY e.id DESC LIMIT 1)
                   FROM run_log r WHERE LOWER(r.status) = 'running'""")
    dead = [row[0] for row in cur.fetchall() if _is_dead(*row[1:])]
    if dead:
        cur.execute("""UPDATE run_log SET status = 'TIMED_OUT', finished_at = %s,
                              error_summary = 'Interrupted: the run stopped reporting progress'
                       WHERE run_id = ANY(%s) AND LOWER(status) = 'running'""",
                    (datetime.now(timezone.utc).isoformat(), dead))
        logger.warning("Closed %d interrupted discovery run(s): %s", len(dead), ", ".join(dead))
    return len(dead)


def record_starter(cur, run_id: str) -> None:
    """Save which account started the run; its log is only for them and the owner.

    A scheduled run has no account. Failing to save one (migration 032 not run yet)
    doesn't stop the run, it leaves the log to the owner. The caller commits."""
    user_id = ai_keys.current_user()
    if user_id is None:
        return
    cur.execute("SAVEPOINT starter")
    try:
        cur.execute("UPDATE run_log SET user_id = %s WHERE run_id = %s", (user_id, run_id))
    except psycopg2.Error as e:
        cur.execute("ROLLBACK TO SAVEPOINT starter")
        logger.warning("Could not save who started run %s: %s", run_id, type(e).__name__)


def claim_run(run_id: str, triggered_by: str, status: str = "running") -> bool:
    """Record `run_id` as the active run. False if another run is active; raises if the database fails."""
    from core.services.application_service import _conn
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (_CLAIM_LOCK_KEY,))
            expire_dead_runs(cur)
            cur.execute("SELECT 1 FROM run_log WHERE LOWER(status) = 'running' LIMIT 1")
            free = cur.fetchone() is None
            if free:
                # Same clock as the run's other timestamps: the web app writes local time, the scheduler UTC.
                now = datetime.now() if status == "running" else datetime.now(timezone.utc)
                cur.execute("INSERT INTO run_log (run_id, triggered_by, started_at, status) VALUES (%s,%s,%s,%s)",
                            (run_id, triggered_by, now.isoformat(), status))
                record_starter(cur, run_id)
        conn.commit()
        return free
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
