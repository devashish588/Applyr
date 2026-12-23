"""Find Greenhouse, Lever and Ashby boards for many companies and add them as job sources.

    python scripts/discover_ats_boards.py [--dry-run] [--careers-ops "D:/Ai course/career-ops/portals.yml"]

Live boards found under the company's full name are added switched on (each run
keeps only the jobs that fit the user); a board found under a shorter name may
belong to another company and is added switched off.

    --systems workable,recruitee   probe only these job systems
    --enable-live                  re-check saved boards that are switched off and
                                   switch on the full-name ones that still list jobs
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

BOARD_URL = re.compile(r"(greenhouse\.io|lever\.co|ashbyhq\.com|workable\.com)/(?:embed/job_board\?for=|v1/boards?/)?([A-Za-z0-9._%-]+)")
RECRUITEE_URL = re.compile(r"([a-z0-9-]+)\.recruitee\.com")


def _key(url: str):
    r = RECRUITEE_URL.search(url or "")
    if r:
        return ("recruitee", r.group(1).lower())
    m = BOARD_URL.search(url or "")
    return (m.group(1).split(".")[0], m.group(2).lower()) if m else None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dry-run", action="store_true", help="probe and report, add nothing")
    ap.add_argument("--careers-ops", default="D:/Ai course/career-ops/portals.yml")
    ap.add_argument("--workers", type=int, default=6)
    ap.add_argument("--from-report", action="store_true", help="add the boards in data/ats_boards.json without probing again")
    ap.add_argument("--systems", default="", help="comma list of job systems to probe (default: all)")
    ap.add_argument("--enable-live", action="store_true", help="switch on saved full-name boards that still list jobs")
    args = ap.parse_args()
    if args.enable_live:
        return _enable_live(args.workers, args.dry_run)
    systems = tuple(x.strip() for x in args.systems.split(",") if x.strip()) or None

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
    boards = discover(names, _http_get, fit, workers=args.workers, systems=systems)
    fitting = [b for b in boards if b.fitting]
    print(f"Live boards: {len(boards)}; with at least one job that fits you: {len(fitting)}")

    (ROOT / "data").mkdir(exist_ok=True)
    if systems:  # a partial probe adds to the report instead of replacing it
        old = json.loads(report.read_text(encoding="utf-8")) if report.exists() else []
        have = {b["url"] for b in old}
        report.write_text(json.dumps(old + [asdict(b) for b in boards if b.url not in have], indent=1), encoding="utf-8")
    else:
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
        on = b.slug in slugs(b.company)[:2]
        svc.upsert(b.url, name=b.company, enabled=on)
        added_on += on
        added_off += not on
    print(f"Added {added_on} boards switched on and {added_off} switched off "
          f"(boards already in job sources were left as they are).")


ATS_OF = {"greenhouse": "greenhouse", "lever": "lever", "ashbyhq": "ashby", "workable": "workable", "recruitee": "recruitee"}


def _enable_live(workers: int, dry_run: bool):
    from concurrent.futures import ThreadPoolExecutor
    from core.services.board_discovery import live_jobs
    svc = get_job_source_service()
    off = []
    for s in svc.list_sources():
        k = _key(s.url)
        if s.enabled or s.source_type != "ats" or not k or k[0] not in ATS_OF:
            continue
        if k[1] in slugs(s.name)[:2]:  # the board is the company's own, not a short-name guess
            off.append((s, ATS_OF[k[0]], k[1]))
    print(f"Re-checking {len(off)} switched-off full-name boards...", flush=True)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        counts = list(pool.map(lambda t: live_jobs(t[1], t[2], _http_get), off))
    live = [(t[0], n) for t, n in zip(off, counts) if n > 0]
    print(f"Still listing jobs: {len(live)}; silent or empty: {len(off) - len(live)}")
    if not dry_run and live:
        from datetime import datetime
        db = get_db()
        conn = db._conn()
        try:  # one statement: saving each source through the service takes about a second apiece
            with conn.cursor() as cur:
                cur.execute("UPDATE job_sources SET enabled = TRUE, updated_at = %s WHERE id = ANY(%s)",
                            (datetime.now().isoformat(), [s.id for s, _ in live]))
            conn.commit()
        finally:
            db._put_conn(conn)
        print(f"Switched on {len(live)} boards.")


if __name__ == "__main__":
    main()
