"""Find Greenhouse, Lever and Ashby boards for many companies and add them as job sources.

    python scripts/discover_ats_boards.py [--dry-run] [--careers-ops "D:/Ai course/career-ops/portals.yml"]

Boards with at least one job that fits the user (role, level, India or worldwide
remote) are added switched on; other live boards are added switched off.
Boards already in job sources are left exactly as they are. A report is
written to data/ats_boards.json.
"""
import argparse
import json
import re
import sys
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from core.services.board_discovery import company_names, discover, slugs  # noqa: E402
from core.services.fit_rules import INDIA, WORLDWIDE, check, fit_context  # noqa: E402
from core.services.job_source_adapters import _http_get  # noqa: E402
from core.services.job_source_service import get_job_source_service  # noqa: E402
from db.db_client import get_db  # noqa: E402

BOARD_URL = re.compile(r"(greenhouse\.io|lever\.co|ashbyhq\.com)/(?:embed/job_board\?for=|v1/boards?/)?([A-Za-z0-9._%-]+)")


def _key(url: str):
    m = BOARD_URL.search(url or "")
    return (m.group(1).split(".")[0], m.group(2).lower()) if m else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="probe and report, add nothing")
    ap.add_argument("--careers-ops", default="D:/Ai course/career-ops/portals.yml")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--from-report", action="store_true", help="add the boards in data/ats_boards.json without probing again")
    args = ap.parse_args()

    report = ROOT / "data" / "ats_boards.json"
    if args.from_report:
        from core.services.board_discovery import Board
        boards = [Board(**b) for b in json.loads(report.read_text(encoding="utf-8"))]
        return _add(boards)
    db = get_db()
    conn = db._conn()
    try:
        names = company_names(conn)
        conn.rollback()
    finally:
        db._put_conn(conn)
    co = Path(args.careers_ops)
    if co.exists():  # the career-ops board list: its slugs are tried as names
        names += sorted({m.group(2) for m in BOARD_URL.finditer(co.read_text(encoding="utf-8"))})

    profile, resume, matcher = fit_context(max_age=0)
    def fit(p):
        # To switch a board on, a job must clearly be in India or remote (an unknown city is not enough).
        loc = p["location"] or ""
        where_ok = INDIA.search(loc) or WORLDWIDE.search(loc) or loc.strip().lower() in ("remote", "remote, ")
        return bool(where_ok) and not check({"title": p["title"], "location": loc, "jd_text": ""}, profile, resume, matcher)
    print(f"Probing {len(names)} company names on Greenhouse, Lever and Ashby...", flush=True)
    boards = discover(names, _http_get, fit, workers=args.workers)
    fitting = [b for b in boards if b.fitting]
    print(f"Live boards: {len(boards)}; with at least one job that fits you: {len(fitting)}")

    (ROOT / "data").mkdir(exist_ok=True)
    report.write_text(json.dumps([asdict(b) for b in boards], indent=1), encoding="utf-8")
    if not args.dry_run:
        _add(boards)


def _add(boards):
    svc = get_job_source_service()
    have = {_key(s.url) for s in svc.list_sources()}
    added_on = added_off = 0
    for b in boards:
        if (b.ats if b.ats != "ashby" else "ashbyhq", b.slug) in have or (b.ats, b.slug) in have:
            continue
        # Jobs take their company name from the board, so only a board found under the
        # company's full name is switched on; a short-name match ("silver" for
        # "Silver King ...") may belong to another company and is saved switched off.
        on = bool(b.fitting) and b.slug in slugs(b.company)[:2]
        svc.upsert(b.url, name=b.company, enabled=on)
        added_on += on
        added_off += not on
    print(f"Added {added_on} boards switched on and {added_off} switched off "
          f"(boards already in job sources were left as they are).")


if __name__ == "__main__":
    main()
