"""
One discovery run at a time, for the web app and the scheduled runs alike.

The `run_log` row is the claim: a run is active while its row says "running".
claim_run() checks and inserts that row in one transaction, so two starts can
never both win, and any terminal status frees the way for the next run. (A
session advisory lock can't do this job: it goes when its connection closes, and
through Neon's pooler it can also outlive the process that took it.)

A run whose process died (the free server slept, restarted or was redeployed)
never writes a terminal status. So a live run "beats": its process refreshes one
pipeline_events row every 30 seconds, and claiming first closes runs whose beat
stopped. Runs from before beats existed are closed once they've gone quiet.
"""
from __future__ import annotations

import logging
import os
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone

import psycopg2

from core.ai import keys as ai_keys

logger = logging.getLogger(__name__)

# Held only for the length of the claim. Not 43, the old session-lock key, which
# may still be held on a pooled connection.
_CLAIM_LOCK_KEY = 44

HEARTBEAT = "heartbeat"  # the step of the row a live run refreshes; never shown in its log
BEAT_SECONDS = 30
# Long enough for a slow database or a busy server to miss several beats.
BEAT_STALE_MINUTES = 2

# For runs without a beat. Runs from the web app save progress events, so silence means the process died.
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


def _is_dead(triggered_by, started_at, last_event, last_beat) -> bool:
    beat = _age(last_beat)
    if beat is not None:
        return beat > timedelta(minutes=BEAT_STALE_MINUTES)
    limit = NO_PROGRESS_MINUTES if triggered_by in _NO_PROGRESS_TRIGGERS else QUIET_MINUTES
    # A time in the future was saved in another machine's time zone, so it says nothing
    # about when: a laptop on Indian time would otherwise block the server for 6 hours.
    ages = [a for a in (_age(started_at), _age(last_event)) if a is not None and a > timedelta(minutes=-5)]
    return not ages or min(ages) > timedelta(minutes=limit)


def _last(step_test: str) -> str:
    return (f"(SELECT e.timestamp FROM pipeline_events e WHERE e.run_id = r.run_id "
            f"AND e.step {step_test} '{HEARTBEAT}' ORDER BY e.id DESC LIMIT 1)")


def expire_dead_runs(cur) -> int:
    """Close "running" rows whose process is gone. The caller commits."""
    cur.execute(f"""SELECT r.run_id, r.triggered_by, r.started_at, {_last("IS DISTINCT FROM")}, {_last("=")}
                    FROM run_log r WHERE LOWER(r.status) = 'running'""")
    dead = [row[0] for row in cur.fetchall() if _is_dead(*row[1:])]
    if dead:
        cur.execute("""UPDATE run_log SET status = 'TIMED_OUT', finished_at = %s,
                              error_summary = 'Discovery stopped because the server restarted. The jobs it had saved are kept; you can run it again.'
                       WHERE run_id = ANY(%s) AND LOWER(status) = 'running'""",
                    (datetime.now(timezone.utc).isoformat(), dead))
        logger.warning("Closed %d interrupted discovery run(s): %s", len(dead), ", ".join(dead))
    return len(dead)


def _beat(cur, run_id: str) -> None:
    now = datetime.now(timezone.utc).isoformat()
    cur.execute("UPDATE pipeline_events SET timestamp = %s WHERE run_id = %s AND step = %s", (now, run_id, HEARTBEAT))
    if cur.rowcount == 0:
        cur.execute("INSERT INTO pipeline_events (run_id, timestamp, step) VALUES (%s,%s,%s)", (run_id, now, HEARTBEAT))


@contextmanager
def beating(run_id: str, every: float = BEAT_SECONDS):
    """Keep `run_id` marked as alive while the block runs. Never raises for a missed beat."""
    from core.services.application_service import _conn
    stop = threading.Event()

    def loop():
        while not stop.wait(every):
            try:
                conn = _conn()
                try:
                    with conn.cursor() as cur:
                        _beat(cur, run_id)
                    conn.commit()
                except Exception:
                    conn.rollback()
                    raise
                finally:
                    conn.close()
            except Exception as e:
                logger.warning("Run %s missed a heartbeat: %s", run_id, type(e).__name__)

    thread = threading.Thread(target=loop, daemon=True, name=f"beat-{run_id}")
    thread.start()
    try:
        yield
    finally:
        stop.set()
        thread.join(timeout=5)


def active_run() -> dict | None:
    """The run in progress: {run_id, scheduled, text}, text being what to tell someone who must wait."""
    from core.services.application_service import _conn
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT run_id, triggered_by, started_at FROM run_log WHERE LOWER(status) = 'running' "
                        "ORDER BY id DESC LIMIT 1")
            row = cur.fetchone()
        conn.rollback()
    finally:
        conn.close()
    if not row:
        return None
    run_id, triggered_by, started_at = row
    scheduled = triggered_by in ("cron", "scheduler")
    age, when = _age(started_at), ""
    if age is not None and age >= timedelta(0):
        n = int(age.total_seconds() // 60)
        when = " just now" if n < 1 else f" {n} minute{'' if n == 1 else 's'} ago"
    return {"run_id": run_id, "scheduled": scheduled,
            "text": f"{'a scheduled run began' if scheduled else 'a run was started in the app'}{when}"}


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
                _beat(cur, run_id)
        conn.commit()
        return free
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()
