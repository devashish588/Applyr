"""Check the fit rules again for jobs saved as passing (fit_flags '[]').

Jobs saved before their experience years were parsed kept '[]' even when they ask
for far more experience than the user has. By default this only counts what would
change (read-only); --apply writes the new flags.

    python scripts/backfill_fit_flags.py [--apply]
"""
import argparse
import json
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.services.fit_rules import check, fit_context  # noqa: E402
from core.services.job_trust import reasons_json  # noqa: E402
from db.db_client import get_db  # noqa: E402

if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--apply", action="store_true", help="write the new flags (default: count only)")
    apply = ap.parse_args().apply
    profile, resume, matcher = fit_context(max_age=0)
    db = get_db()
    conn = db._conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id, title, jd_text, location, exp_min_years FROM jobs WHERE fit_flags = '[]'")
            cols = [d[0] for d in cur.description]
            jobs = [dict(zip(cols, r)) for r in cur.fetchall()]
        updates, why = [], Counter()
        for j in jobs:
            flags = check(j, profile, resume, matcher)
            if flags:
                updates.append((reasons_json(flags), j["id"]))
                why.update(f.split(" (")[0] for f in flags)
        if apply and updates:
            from psycopg2.extras import execute_batch
            with conn.cursor() as cur:
                execute_batch(cur, "UPDATE jobs SET fit_flags = %s WHERE id = %s AND fit_flags = '[]'",
                              updates, page_size=500)
            conn.commit()
        else:
            conn.rollback()
        print(json.dumps({"checked": len(jobs), "would_flag" if not apply else "flagged": len(updates),
                          "reasons": dict(why.most_common()),
                          "sample_ids": [i for _, i in updates[:20]]}, indent=2))
    finally:
        db._put_conn(conn)
