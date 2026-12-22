"""Phase 4: standalone entrypoint for the scheduled-discovery process.

Runs the shared discovery pipeline once and exits — meant to be invoked by
an external scheduler (a Render Cron Job, a GitHub Actions cron step, etc.),
not by the web process itself. A free-tier web dyno can sleep when idle, so
an in-process APScheduler running inside the web service is unreliable for
production; this script lets discovery run as its own short-lived job
against the same shared Postgres database, independent of whether the web
service happens to be awake.

Reuses SchedulerService's existing advisory-lock + run-record bookkeeping
(trigger_run), so a cron-triggered run and a manual "Run now" trigger from
the UI can never overlap.

Exit codes: 0 = SUCCEEDED/PARTIAL/skipped (another run already in progress),
1 = FAILED or timed out waiting for completion.
"""
from __future__ import annotations

import logging
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db.db_client  # noqa: E402,F401  loads the app's settings (DATABASE_URL), as the web app does

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("run_scheduled_discovery")

POLL_INTERVAL_SECONDS = 10
# Reading ~100 sources takes ~15 min before any job is scored, so 20 min cut runs
# off mid-way (the run thread dies with this script). Override with DISCOVERY_MAX_WAIT_SECONDS.
MAX_WAIT_SECONDS = int(os.getenv("DISCOVERY_MAX_WAIT_SECONDS", str(60 * 60)))


def main() -> int:
    from core.services.scheduler_service import get_scheduler_service

    svc = get_scheduler_service()
    run_id = svc.trigger_run(triggered_by="cron")
    if not run_id:
        logger.info("Skipped — another pipeline run is already active.")
        return 0

    logger.info("Started run %s, waiting for completion...", run_id)
    waited = 0
    while waited < MAX_WAIT_SECONDS:
        time.sleep(POLL_INTERVAL_SECONDS)
        waited += POLL_INTERVAL_SECONDS
        for run in svc.get_run_history(limit=5):
            if run.get("run_id") != run_id:
                continue
            status = run.get("status")
            if status in ("SUCCEEDED", "PARTIAL"):
                logger.info("Run %s finished: %s", run_id, status)
                return 0
            if status in ("FAILED", "TIMED_OUT"):
                logger.error("Run %s finished: %s — %s", run_id, status, run.get("error_summary"))
                return 1
            break  # still RUNNING

    logger.error("Run %s did not finish within %ss", run_id, MAX_WAIT_SECONDS)
    # The run's thread ends with this process: record that, or the RUNNING row
    # blocks every later run ("another pipeline run is already active").
    mark_timed_out(svc, run_id)
    return 1


def mark_timed_out(svc, run_id: str) -> None:
    from core.services.scheduler_service import _now
    try:
        svc._update_run_record(run_id, status="TIMED_OUT", finished_at=_now(),
                               error_summary=f"Discovery script stopped waiting after {MAX_WAIT_SECONDS}s")
    except Exception as e:  # never hide the timeout itself
        logger.error("Could not mark run %s timed out: %s", run_id, e)


if __name__ == "__main__":
    sys.exit(main())
