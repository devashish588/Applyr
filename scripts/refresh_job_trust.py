"""Run the job trust refresh now: liveness check plus real-job rescoring (needs migration 028).

    python scripts/refresh_job_trust.py [--generic-limit N]
"""
import argparse
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.services.job_liveness import GENERIC_PER_RUN, refresh_trust  # noqa: E402

MAX_WAIT_SECONDS = 45 * 60


def wait_for_discovery(every: float = 30, limit: float = MAX_WAIT_SECONDS) -> bool:
    """Let a discovery run that is working finish first: both write to the jobs table.
    False if it was still going after `limit`; the check then runs anyway."""
    from core.services.run_claim import active_run
    stop = time.monotonic() + limit
    while True:
        try:
            if not active_run():
                return True
        except Exception as e:
            print(f"Could not see whether discovery is running: {type(e).__name__}", file=sys.stderr)
            return True
        if time.monotonic() >= stop:
            return False
        time.sleep(every)


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--generic-limit", type=int, default=GENERIC_PER_RUN, help="page checks for jobs not on a company board API")
    args = ap.parse_args()
    wait_for_discovery()
    print(json.dumps(refresh_trust(args.generic_limit), indent=2))
