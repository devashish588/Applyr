"""Report the PRD release targets on the live library (phase 4 gate).

    90%+ of shown jobs have a posting date
    every shown job checked live within the last 24 hours
    500+ company job boards that returned jobs

Read-only. Usage: venv/Scripts/python.exe scripts/prd_targets.py
"""
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import db.db_client  # noqa: E402,F401  (loads settings)
from db.db_client import get_db  # noqa: E402


def targets() -> dict:
    db = get_db()
    shown = db.shown_where()
    since = (datetime.now(timezone.utc) - timedelta(hours=24)).replace(tzinfo=None).isoformat(timespec="seconds")
    conn = db._conn()
    try:
        with conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*), COUNT(*) FILTER (WHERE posted_at IS NOT NULL AND posted_at <> ''), "
                        f"COUNT(*) FILTER (WHERE last_checked_at >= %s) FROM jobs WHERE {shown}", (since,))
            total, dated, checked = cur.fetchone()
            cur.execute("SELECT COUNT(*) FROM job_sources WHERE enabled AND source_type = 'ats' AND last_success_at IS NOT NULL")
            boards = cur.fetchone()[0]
    finally:
        db._put_conn(conn)
    pct = lambda n: round(100 * n / total) if total else 0
    return {"shown": total, "dated": dated, "dated_pct": pct(dated), "checked_24h": checked,
            "checked_pct": pct(checked), "live_boards": boards,
            "met": {"dated": pct(dated) >= 90, "checked": total > 0 and checked == total, "boards": boards >= 500}}


if __name__ == "__main__":
    t = targets()
    print(f"Shown jobs:                {t['shown']}")
    print(f"Dated:                     {t['dated']} ({t['dated_pct']}%)  target 90%   {'met' if t['met']['dated'] else 'NOT met'}")
    print(f"Checked live in 24 hours:  {t['checked_24h']} ({t['checked_pct']}%)  target 100%  {'met' if t['met']['checked'] else 'NOT met'}")
    print(f"Live company boards:       {t['live_boards']}  target 500   {'met' if t['met']['boards'] else 'NOT met'}")
