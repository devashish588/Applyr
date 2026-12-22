"""Run the job trust refresh now: liveness check plus real-job rescoring (needs migration 028).

    python scripts/refresh_job_trust.py [--generic-limit 150]
"""
import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.services.job_liveness import refresh_trust  # noqa: E402

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--generic-limit", type=int, default=150, help="page checks for jobs not on Greenhouse, Lever or Ashby")
    print(json.dumps(refresh_trust(ap.parse_args().generic_limit), indent=2))
