"""Daily trust refresh (PRD phase 1, R2 + R3).

1. Liveness: re-fetch each Greenhouse, Lever and Ashby board that has open jobs
   in the library and compare job IDs. A job whose ID is gone gets closed_at;
   one still listed gets last_checked_at. Workday jobs are checked one by one
   through their public job API. Other hosts get a plain page check (404/410,
   or a notice that the job is closed). Jobs Discover shows go first and are never cut
   by the per-run cap (PRD phase 4: every shown job checked within 24 hours).
   A job its source listed again in the last 24 hours counts as live, which
   covers sites that block automated checks (Indeed, Glassdoor, LinkedIn).
2. Score: recompute real_score / real_reasons for every canonical job, with
   repost counts from the library (same company + normalised title, new URL,
   within 90 days).

Runs once a day: from .github/workflows/daily-job-check.yml through
scripts/refresh_job_trust.py, or from the in-process scheduler where that is on.
"""
from __future__ import annotations

import json
import logging
import re
import time
from collections import defaultdict
from core.services import my_jobs
from datetime import datetime, timedelta, timezone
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
    ("apply.workable.com", re.compile(r"apply\.workable\.com/([\w-]+)/j/([A-Za-z0-9]+)"),
     "https://apply.workable.com/api/v1/widget/accounts/{board}",
     lambda d: {str(j.get("shortcode")): str(j.get("published_on") or "") for j in (d or {}).get("jobs", [])}),
    ("recruitee.com", re.compile(r"([a-z0-9-]+)\.recruitee\.com/o/([\w-]+)"),
     "https://{board}.recruitee.com/api/offers/",
     lambda d: {str(o.get("slug")): str(o.get("published_at") or "")[:19]
                for o in (d or {}).get("offers", []) if o.get("status", "published") == "published"}),
)


def read_from_board(url: str, source: str) -> bool:
    """True when the job came straight from its company board's API (the link and the
    source are both that board): reading it there just confirmed it open."""
    url, source = url or "", (source or "").lower()
    return any(host in source and pat.search(url) for host, pat, _api, _dates in BOARDS)


GENERIC_PER_RUN = 1500  # every job page in the library, read side by side
PAGE_WORKERS = 6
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


WORKDAY_JOB = re.compile(r"^(https?://([^.]+)\.wd\d+\.myworkdayjobs\.com)/(?:[a-z]{2}-[A-Z]{2}/)?([^/]+)(/job/.+)$")
RELISTED_HOURS = 24


def _api_job_open(url: str) -> tuple[bool | None, str] | None:
    """Per-job API check for Workday (SmartRecruiters' robots.txt disallows its API); None for other URLs.

    Returns (True = listed / False = 404 or 410 / None = can't tell, posting date or "")."""
    from core.services.job_source_adapters import _http_json
    m = WORKDAY_JOB.match(url or "")
    if m:
        base, tenant, site, path = m.groups()
        status, data, cat = _http_json("GET", f"{base}/wday/cxs/{tenant}/{site}{path}")
        if status in (404, 410):
            return False, ""
        if cat or not data:
            return None, ""
        info = data.get("jobPostingInfo") or {}
        if not info:
            return False, ""
        return True, str(info.get("startDate") or "")[:19]
    return None


def _relisted(last_seen: str | None, now: datetime) -> bool:
    """Did a discovery run list this job again in the last 24 hours? last_seen_at is local time."""
    if not last_seen:
        return False
    try:
        seen = datetime.fromisoformat(str(last_seen).replace("Z", "+00:00"))
    except ValueError:
        return False
    seen = seen.astimezone() if seen.tzinfo is None else seen
    return now - seen.astimezone(timezone.utc) <= timedelta(hours=RELISTED_HOURS)


# "Sorry this job is no longer available": some sites keep a closed job's page up. Matched only
# at the start of a piece of text, so "until this position has been filled" is not a match.
CLOSED_NOTICE = re.compile(
    r"\s*(?:(?:we(?:'|\u2019)re |we are )?sorry\b[,.!:]?\s*|unfortunately,?\s*)?(?:but )?(?:this|the) "
    r"(?:job|position|role|vacancy|posting|listing|opening|opportunity)\b(?: (?:posting|listing|opening|ad|advert))?"
    r"(?: (?:that )?you(?:'|\u2019)?(?: a)?re (?:looking for|trying to (?:view|access)))? "
    r"(?:(?:is|are) no longer (?:available|open|active|accepting applications)|"
    r"has (?:now )?expired|has (?:already |now )?been (?:filled|closed))\b", re.I)
STILL_ADVERTISED = re.compile(r'"@type"\s*:\s*"JobPosting"')  # JSON-LD that search engines list the job from


def _says_closed(html: str) -> bool:
    """Does the page show a notice that this job is closed? Closing a job is final, so a
    notice that may be hidden (scripts, hidden parts, a job still marked up as open) doesn't count."""
    if not re.search(r"no longer|expired|been (?:filled|closed)", html, re.I) or STILL_ADVERTISED.search(html):
        return False
    from bs4 import BeautifulSoup
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup.select('script, style, template, noscript, [hidden], [aria-hidden="true"], '
                           '[style*="display:none"], [style*="display: none"]'):
        tag.decompose()
    texts = list(soup.stripped_strings)
    if any("{{" in text for text in texts):  # an unfilled template holds every message, shown or not
        return False
    return any(CLOSED_NOTICE.match(text) for text in texts)


def _page_open(url: str) -> tuple[bool | None, str]:
    """(True = page loads / False = 404, 410 or a "job closed" notice / None = can't tell,
    schema.org datePosted or "")."""
    from core.services.job_source_adapters import _http_get
    status, text, cat = _http_get(url)
    if status in (404, 410):
        return False, ""
    if not cat and status and status < 400:
        if _says_closed(text or ""):
            return False, ""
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


def check_liveness(connect, generic_limit: int = GENERIC_PER_RUN, shown_where: str | None = None) -> dict:
    """`connect()` is a context manager yielding a fresh, working connection.

    The network checks take minutes; Neon drops idle connections, so the job list
    is read up front and results are saved in short batches on new connections.
    `shown_where` (SQL) marks the jobs Discover shows: they are checked first and
    the per-run cap on page checks never skips them."""
    now = _now()
    now_dt = datetime.now(timezone.utc)
    shown_sql = f"({shown_where})" if shown_where else "FALSE"
    with connect() as conn, conn.cursor() as cur:
        cur.execute(f"SELECT id, url, last_seen_at, {shown_sql} AS shown FROM {my_jobs.source()} WHERE closed_at IS NULL "
                    "AND is_duplicate_of IS NULL AND url LIKE 'http%%' "
                    f"ORDER BY {shown_sql} DESC, last_checked_at NULLS FIRST, id DESC")
        rows = cur.fetchall()
    boards: dict[tuple[int, str], list[tuple[int, str]]] = defaultdict(list)
    generic: list[tuple[int, str, bool]] = []
    relisted: list[int] = []
    for jid, url, last_seen, shown in rows:
        b = _board_of(url)
        if b:
            boards[(b[0], b[1])].append((jid, b[2]))
            continue
        host = urlparse(url).netloc.lower()
        if any(h in host for h in NO_BOTS + CHAT_HOSTS + TEST_HOSTS):
            if _relisted(last_seen, now_dt):  # its source listed it again today: live, by the source's word
                relisted.append(jid)
            continue
        generic.append((jid, url, bool(shown)))  # a blocked or failed check stays "unknown", never "closed"
    open_ids, closed_ids, unknown, dates = list(relisted), [], 0, []
    last_seen_of = {r[0]: r[2] for r in rows}
    totals = {"open": 0, "closed": 0, "dates": 0}
    pending = len(relisted)

    def flush(force=False):
        nonlocal open_ids, closed_ids, dates, pending
        if force or pending >= SAVE_EVERY:
            _save(connect, now, open_ids, closed_ids, dates)
            totals["open"] += len(open_ids); totals["closed"] += len(closed_ids); totals["dates"] += len(dates)
            open_ids, closed_ids, dates, pending = [], [], [], 0

    for (kind, board), jobs in boards.items():
        live = _fetch_ids(kind, board)
        if live is None:
            for jid, _ in jobs:  # board unreadable: still live if its source listed it again today
                if _relisted(last_seen_of.get(jid), now_dt):
                    open_ids.append(jid)
                else:
                    unknown += 1
            pending += len(jobs)
            continue
        for jid, job_id in jobs:
            (open_ids if job_id in live else closed_ids).append(jid)
            if live.get(job_id):
                dates.append((live[job_id], jid))
        pending += len(jobs)
        flush()
        time.sleep(0.2)
    shown_generic = [g for g in generic if g[2]]
    rest = [g for g in generic if not g[2]][:max(0, generic_limit - len(shown_generic))]
    def look(item):
        jid, url, _shown = item
        api = _api_job_open(url)
        state, posted = api if api is not None else _page_open(url)
        time.sleep(0.3)  # per worker: at most a few requests a second in all
        return jid, state, posted

    from concurrent.futures import ThreadPoolExecutor
    with ThreadPoolExecutor(max_workers=PAGE_WORKERS) as pool:
        looked = list(pool.map(look, shown_generic + rest))
    for jid, state, posted in looked:
        if state is None and _relisted(last_seen_of.get(jid), now_dt):
            state = True  # the page can't be read, but its source listed it again today
        if state is None:
            unknown += 1
        else:
            (open_ids if state else closed_ids).append(jid)
        if posted:
            dates.append((posted, jid))
        pending += 1
        flush()
    flush(force=True)
    return {"boards": len(boards), "open": totals["open"], "closed": totals["closed"], "unknown": unknown,
            "dates_found": totals["dates"],
            "relisted": len(relisted), "generic_skipped": len(generic) - len(shown_generic) - len(rest)}


def _role_key(job: dict) -> str:
    """Same company, same normalised title, same site: a copy on another site is not a repost."""
    from core.services.job_canonical_service import normalize_title
    c = re.sub(r"[^a-z0-9]", "", (job.get("company") or "").lower())
    t = re.sub(r"\s+", " ", normalize_title(job.get("title") or "").lower()).strip()
    return f"{c}|{t}|{urlparse(job.get('url') or '').netloc.lower()}"


def rescore(conn) -> dict:
    private = ", private_to" if my_jobs.can_keep_private() else ""
    with conn.cursor() as cur:
        cur.execute("SELECT id, title, company, url, source, jd_text, posted_at, scraped_at, last_seen_at, "
                    f"last_checked_at, closed_at, location, exp_min_years{private} FROM jobs WHERE is_duplicate_of IS NULL")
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
                  if o["id"] != j["id"] and not o.get("private_to") and o["url"] != j["url"] and _within_days(seen, o.get("scraped_at"), 90)]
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
        from core.services.experience_bands import parse_min_max
        from core.services.fit_rules import check, fit_context
        profile, resume, matcher = fit_context(max_age=0)
        own = my_jobs.acting()
        fits, years = [], []
        for j in jobs:
            # Jobs saved while "0-3 Yrs" was read as 3+ years get the range they state.
            if j.get("exp_min_years"):
                lo, hi = parse_min_max(j.get("jd_text"))
                if lo is not None and lo < j["exp_min_years"]:
                    j["exp_min_years"] = lo
                    years.append((lo, hi, j["id"]))
            if own:
                continue  # each account's are kept apart, see my_jobs
            flags = check(j, profile, resume, matcher)
            misfit += bool(flags)
            fits.append((reasons_json(flags), j["id"]))
        with conn.cursor() as cur:
            from psycopg2.extras import execute_batch
            execute_batch(cur, "UPDATE jobs SET fit_flags = %s WHERE id = %s", fits, page_size=500)
            if years:
                execute_batch(cur, "UPDATE jobs SET exp_min_years = %s, exp_max_years = %s WHERE id = %s", years, page_size=500)
    conn.commit()
    if has_fit and own:
        my_jobs.check(wait=True)
        with conn.cursor() as cur:
            cur.execute(f"SELECT COUNT(*) FROM {my_jobs.source()} WHERE is_duplicate_of IS NULL AND fit_flags <> '[]'")
            misfit = cur.fetchone()[0]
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
    """The daily check, for the install's owner. Other accounts' jobs are checked when they next look."""
    from core.ai import keys as ai_keys
    uid = ai_keys.current_user()
    with ai_keys.acting_as(uid if uid is not None else ai_keys.owner_user_id()):
        return _refresh_trust(generic_limit)


def _refresh_trust(generic_limit: int) -> dict:
    from db.db_client import get_db
    db = get_db()
    connect = _pool_connect(db)
    try:
        shown = db.shown_where()
    except Exception:
        shown = None
    live = check_liveness(connect, generic_limit, shown_where=shown)
    with connect() as conn:
        scored = rescore(conn)
    try:
        db._disk_invalidate("all_jobs")
    except Exception:
        pass
    result = {**live, **scored}
    logger.info("[trust] refresh: %s", result)
    return result
