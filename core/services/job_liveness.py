"""Daily trust refresh (PRD phase 1, R2 + R3).

1. Liveness: re-fetch each Greenhouse, Lever and Ashby board that has open jobs
   in the library and compare job IDs. A job whose ID is gone gets closed_at;
   one still listed gets last_checked_at. Other hosts get a plain page check
   (404/410 = closed), a capped number per run.
2. Score: recompute real_score / real_reasons for every canonical job, with
   repost counts from the library (same company + normalised title, new URL,
   within 90 days).

Runs from the scheduler once a day and from scripts/refresh_job_trust.py.
"""
from __future__ import annotations

import json
import logging
import re
import time
from collections import defaultdict
from datetime import datetime, timezone
from urllib.parse import urlparse

from core.services.job_trust import CHAT_HOSTS, TEST_HOSTS, reasons_json, score

logger = logging.getLogger(__name__)

def _ms(v) -> str:
    try:
        return datetime.fromtimestamp(int(v) / 1000, timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")
    except (TypeError, ValueError, OSError):
        return ""


# (host test, URL pattern giving (board, job id), API URL, {job id: posting date} from the API payload)
BOARDS = (
    ("greenhouse.io", re.compile(r"greenhouse\.io/(?:embed/job_app\?for=)?([\w-]+)/jobs/(\d+)"),
     "https://boards-api.greenhouse.io/v1/boards/{board}/jobs",
     lambda d: {str(j.get("id")): str(j.get("first_published") or j.get("updated_at") or "")
                for j in (d or {}).get("jobs", [])}),
    ("lever.co", re.compile(r"jobs\.lever\.co/([\w.-]+)/([0-9a-f-]{36})"),
     "https://api.lever.co/v0/postings/{board}?mode=json",
     lambda d: {str(j.get("id")): _ms(j.get("createdAt")) for j in (d if isinstance(d, list) else [])}),
    ("ashbyhq.com", re.compile(r"jobs\.ashbyhq\.com/([^/?#]+)/([0-9a-f-]{36})"),
     "https://api.ashbyhq.com/posting-api/job-board/{board}",
     lambda d: {str(j.get("id")): str(j.get("publishedAt") or "")
                for j in (d or {}).get("jobs", []) if j.get("isListed", True)}),
)
GENERIC_PER_RUN = 150
NO_BOTS = ("linkedin.com", "indeed.", "glassdoor.", "ziprecruiter.")  # always block automated checks
DATE_POSTED = re.compile(r'"datePosted"\s*:\s*"([^"]{8,40})"')


def _now() -> str:
    return datetime.now(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds")


def _board_of(url: str):
    for i, (host, pat, _, _) in enumerate(BOARDS):
        if host in (url or ""):
            m = pat.search(url)
            if m:
                return i, m.group(1).lower(), m.group(2).lower()
    return None


def _fetch_ids(kind: int, board: str) -> dict[str, str] | None:
    """{live job ID: posting date} on a board, or None when it could not be read (leave jobs unknown)."""
    from core.services.job_source_adapters import _http_get
    status, text, cat = _http_get(BOARDS[kind][2].format(board=board))
    if cat or not text:
        return None
    try:
        return {i.lower(): (d or "")[:19] for i, d in BOARDS[kind][3](json.loads(text)).items()}
    except (ValueError, AttributeError):
        return None


def _page_open(url: str) -> tuple[bool | None, str]:
    """(True = page loads / False = 404 or 410 / None = can't tell, schema.org datePosted or "")."""
    from core.services.job_source_adapters import _http_get
    status, text, cat = _http_get(url)
    if status in (404, 410):
        return False, ""
    if not cat and status and status < 400:
        m = DATE_POSTED.search(text or "")
        return True, (m.group(1)[:19] if m else "")
    return None, ""


SAVE_EVERY = 100  # checks between saves, so a long run never holds a database connection open


def _save(connect, now: str, open_ids: list, closed_ids: list, dates: list) -> None:
    if not (open_ids or closed_ids or dates):
        return
    with connect() as conn:
        with conn.cursor() as cur:
            if open_ids:
                cur.execute("UPDATE jobs SET last_checked_at = %s WHERE id = ANY(%s)", (now, open_ids))
            if closed_ids:
                cur.execute("UPDATE jobs SET closed_at = %s, last_checked_at = %s WHERE id = ANY(%s)",
                            (now, now, closed_ids))
            if dates:  # fill posting dates the first save missed; never overwrite one
                from psycopg2.extras import execute_batch
                execute_batch(cur, "UPDATE jobs SET posted_at = %s WHERE id = %s AND posted_at IS NULL", dates)
        conn.commit()


def check_liveness(connect, generic_limit: int = GENERIC_PER_RUN) -> dict:
    """`connect()` is a context manager yielding a fresh, working connection.

    The network checks take minutes; Neon drops idle connections, so the job list
    is read up front and results are saved in short batches on new connections."""
    now = _now()
    with connect() as conn, conn.cursor() as cur:
        cur.execute("SELECT id, url FROM jobs WHERE closed_at IS NULL AND is_duplicate_of IS NULL "
                    "AND url LIKE 'http%%' ORDER BY (posted_at IS NOT NULL), last_checked_at NULLS FIRST, id DESC")
        rows = cur.fetchall()
    boards: dict[tuple[int, str], list[tuple[int, str]]] = defaultdict(list)
    generic: list[tuple[int, str]] = []
    for jid, url in rows:
        b = _board_of(url)
        if b:
            boards[(b[0], b[1])].append((jid, b[2]))
            continue
        host = urlparse(url).netloc.lower()
        if not any(h in host for h in NO_BOTS + CHAT_HOSTS + TEST_HOSTS):
            generic.append((jid, url))  # a blocked or failed check stays "unknown", never "closed"
    open_ids, closed_ids, unknown, dates = [], [], 0, []
    totals = {"open": 0, "closed": 0, "dates": 0}
    pending = 0

    def flush(force=False):
        nonlocal open_ids, closed_ids, dates, pending
        if force or pending >= SAVE_EVERY:
            _save(connect, now, open_ids, closed_ids, dates)
            totals["open"] += len(open_ids); totals["closed"] += len(closed_ids); totals["dates"] += len(dates)
            open_ids, closed_ids, dates, pending = [], [], [], 0

    for (kind, board), jobs in boards.items():
        live = _fetch_ids(kind, board)
        if live is None:
            unknown += len(jobs)
            continue
        for jid, job_id in jobs:
            (open_ids if job_id in live else closed_ids).append(jid)
            if live.get(job_id):
                dates.append((live[job_id], jid))
        pending += len(jobs)
        flush()
        time.sleep(0.2)
    for jid, url in generic[:generic_limit]:
        state, posted = _page_open(url)
        if state is None:
            unknown += 1
        else:
            (open_ids if state else closed_ids).append(jid)
        if posted:
            dates.append((posted, jid))
        pending += 1
        flush()
        time.sleep(0.3)
    flush(force=True)
    return {"boards": len(boards), "open": totals["open"], "closed": totals["closed"], "unknown": unknown,
            "dates_found": totals["dates"],
            "generic_skipped": max(0, len(generic) - generic_limit)}


def _role_key(job: dict) -> str:
    """Same company, same normalised title, same site: a copy on another site is not a repost."""
    from core.services.job_canonical_service import normalize_title
    c = re.sub(r"[^a-z0-9]", "", (job.get("company") or "").lower())
    t = re.sub(r"\s+", " ", normalize_title(job.get("title") or "").lower()).strip()
    return f"{c}|{t}|{urlparse(job.get('url') or '').netloc.lower()}"


def rescore(conn) -> dict:
    with conn.cursor() as cur:
        cur.execute("SELECT id, title, company, url, source, jd_text, posted_at, scraped_at, "
                    "last_checked_at, closed_at, location, exp_min_years FROM jobs WHERE is_duplicate_of IS NULL")
        cols = [d[0] for d in cur.description]
        jobs = [dict(zip(cols, r)) for r in cur.fetchall()]
    # Reposts: same role at the same company under other URLs first seen within 90 days of each other.
    groups: dict[str, list[dict]] = defaultdict(list)
    for j in jobs:
        groups[_role_key(j)].append(j)
    updates, hidden = [], 0
    for j in jobs:
        seen = j.get("scraped_at") or ""
        others = [o for o in groups[_role_key(j)]
                  if o["id"] != j["id"] and o["url"] != j["url"] and _within_days(seen, o.get("scraped_at"), 90)]
        pts, why = score(j, repost_count=len(others))
        hidden += pts < 50
        updates.append((pts, reasons_json(why), j["id"]))
    with conn.cursor() as cur:
        from psycopg2.extras import execute_batch
        execute_batch(cur, "UPDATE jobs SET real_score = %s, real_reasons = %s WHERE id = %s", updates, page_size=500)
        cur.execute("SELECT 1 FROM information_schema.columns WHERE table_name = 'jobs' AND column_name = 'fit_flags'")
        has_fit = cur.fetchone() is not None
    misfit = 0
    if has_fit:  # PRD R7: fresher / India / role rules, recomputed so preference changes apply
        from core.services.fit_rules import check, fit_context
        profile, resume, matcher = fit_context(max_age=0)
        fits = []
        for j in jobs:
            flags = check(j, profile, resume, matcher)
            misfit += bool(flags)
            fits.append((reasons_json(flags), j["id"]))
        with conn.cursor() as cur:
            from psycopg2.extras import execute_batch
            execute_batch(cur, "UPDATE jobs SET fit_flags = %s WHERE id = %s", fits, page_size=500)
    conn.commit()
    return {"scored": len(updates), "below_threshold": hidden, "not_a_fit": misfit}


def _within_days(a: str | None, b: str | None, days: int) -> bool:
    try:
        da, db = datetime.fromisoformat(str(a)[:19]), datetime.fromisoformat(str(b)[:19])
    except ValueError:
        return True
    return abs((da - db).days) <= days


def _pool_connect(db):
    """Context manager over the app's pool that never hands out a connection Neon has dropped."""
    from contextlib import contextmanager

    @contextmanager
    def connect():
        for attempt in range(3):
            conn = db._conn()
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT 1")
                conn.rollback()
                break
            except Exception:
                type(db)._connection_pool.putconn(conn, close=True)
                if attempt == 2:
                    raise
        try:
            yield conn
        except Exception:
            conn.rollback()
            raise
        finally:
            db._put_conn(conn)
    return connect


def refresh_trust(generic_limit: int = GENERIC_PER_RUN) -> dict:
    from db.db_client import get_db
    db = get_db()
    connect = _pool_connect(db)
    live = check_liveness(connect, generic_limit)
    with connect() as conn:
        scored = rescore(conn)
    try:
        db._disk_invalidate("all_jobs")
    except Exception:
        pass
    result = {**live, **scored}
    logger.info("[trust] refresh: %s", result)
    return result
