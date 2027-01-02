"""The shared job library as one account sees it.

jobs holds what is true for everyone (title, company, link, when it was seen).
user_jobs (migration 037) holds what is true for one person: whether it fits and
why not, its score, the match behind it, and whether they hid it. source() gives
the SQL to read both as if they were one jobs table, so no query has to remember.
It also leaves out jobs another account pasted, which are theirs alone.

Whether a job fits depends on the person's preferences and resume. check() works it
out for jobs that were never checked, or were checked for older ones, so a changed
preference applies at once and jobs found by someone else's run get checked too.
"""
from __future__ import annotations

import hashlib
import json
import logging
import threading

from psycopg2 import errors
from psycopg2.extras import execute_values

logger = logging.getLogger(__name__)

RULES = 2              # raise when the fit rules change: every job is then checked again
INLINE = 400           # more unchecked jobs than this are checked in the background
CHUNK = 1000
NOT_CHECKED = '["Not checked yet"]'
_OWN = {
    "fit_flags": f"COALESCE(u.fit_flags, '{NOT_CHECKED}')",
    "fit_score": "u.fit_score",
    "match_details_json": "u.match_details_json",
    "status": "COALESCE(u.status, 'found')",
    "hidden_at": "u.hidden_at",
}
_columns: tuple = ()   # of jobs; empty until migration 037 has run
_working: dict[int, threading.Thread] = {}
_lock = threading.Lock()


def _conn():
    from core.services.application_service import _conn as connect
    return connect()


def _cols() -> tuple:
    global _columns
    if not _columns:
        conn = _conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT table_name, column_name FROM information_schema.columns "
                            "WHERE table_schema = ANY(current_schemas(false)) AND table_name IN ('jobs', 'user_jobs')")
                rows = cur.fetchall()
            conn.rollback()
        finally:
            conn.close()
        if any(t == "user_jobs" for t, _ in rows):
            # In one step: requests arriving together must not each add to the same list.
            _columns = tuple(c for t, c in rows if t == "jobs")
    return _columns


def acting() -> int | None:
    """The account whose own view applies now; None without accounts or before migration 037."""
    from core.ai import keys as ai_keys
    uid = ai_keys.current_user()
    if uid is None:
        return None
    try:
        return int(uid) if _cols() else None
    except Exception as e:
        logger.warning("[my_jobs] per-account jobs unavailable: %s", type(e).__name__)
        return None


def source(alias: str = "jobs", uid: int | None = None) -> str:
    """What to put after FROM or JOIN instead of `jobs`: the table itself, or the account's view of it."""
    uid = acting() if uid is None else (uid if _cols() else None)
    if uid is None:
        return "jobs" if alias == "jobs" else f"jobs {alias}"
    own = ", ".join(f"{_OWN[c]} AS {c}" if c in _OWN else f"s.{c}" for c in _cols())
    return f"(SELECT {own} FROM jobs s LEFT JOIN user_jobs u ON u.job_id = s.id AND u.user_id = {int(uid)} WHERE TRUE{visible('s', uid)}) AS {alias}"


def visible(alias: str, uid: int | None) -> str:
    """" AND ..." for a query on jobs itself: leaves out jobs another account pasted (migration 039)."""
    return "" if uid is None or "private_to" not in _cols() else f" AND ({alias}.private_to IS NULL OR {alias}.private_to = {int(uid)})"


def can_keep_private() -> bool:
    """Whether a pasted job can be kept to its owner: migration 039 may have run since this process started."""
    global _columns
    if "private_to" not in _cols():
        _columns = ()
    return "private_to" in _cols()


def save(cur, uid: int, rows: list[dict]) -> None:
    """Store values for this account's jobs: [{job_id, and any of user_jobs' columns}]. Columns left out keep
    their value. Every row must name the same columns. The caller commits."""
    if not rows:
        return
    cols = [c for c in rows[0] if c != "job_id"]
    execute_values(cur, f"INSERT INTO user_jobs (user_id, job_id, {', '.join(cols)}) VALUES %s "
                        f"ON CONFLICT (user_id, job_id) DO UPDATE SET {', '.join(f'{c} = EXCLUDED.{c}' for c in cols)}",
                   [(uid, r["job_id"], *(r[c] for c in cols)) for r in {r["job_id"]: r for r in rows}.values()], page_size=500)


def checked_for(profile: dict, resume: dict) -> str:
    """Names the preferences and resume a check was made for."""
    from core.services.fit_rules import india_based
    from core.services.relevance import experience_level
    from core.services.role_match import role_names
    said = [RULES, sorted(r.lower() for r in role_names(profile, resume)), experience_level(profile), india_based(profile, resume)]
    return hashlib.sha1(json.dumps(said).encode()).hexdigest()[:16]


_TODO = ("FROM jobs j LEFT JOIN user_jobs u ON u.job_id = j.id AND u.user_id = %s "
         "WHERE j.is_duplicate_of IS NULL AND j.closed_at IS NULL AND u.checked_for IS DISTINCT FROM %s")


def _check_all(uid: int, profile, resume, matcher, key: str) -> None:
    from core.services.fit_rules import check as fits
    from core.services.job_trust import reasons_json
    last = 1 << 60
    while True:
        conn = _conn()
        try:
            with conn.cursor() as cur:
                cur.execute(f"SELECT j.id, j.title, j.location, j.exp_min_years {_TODO}{visible('j', uid)} AND j.id < %s ORDER BY j.id DESC LIMIT %s",
                            (uid, key, last, CHUNK))
                jobs = [dict(zip(("id", "title", "location", "exp_min_years"), r)) for r in cur.fetchall()]
                if not jobs:
                    return
                flags = {j["id"]: fits(j, profile, resume, matcher) for j in jobs}
                # The job's text is long and only matters while the title and place leave it open.
                unsure = [j["id"] for j in jobs if len(flags[j["id"]]) < 2]
                cur.execute("SELECT id, jd_text FROM jobs WHERE id = ANY(%s)", (unsure,))
                texts = dict(cur.fetchall())
                for j in jobs:
                    if texts.get(j["id"]):
                        flags[j["id"]] = fits({**j, "jd_text": texts[j["id"]]}, profile, resume, matcher)
                save(cur, uid, [{"job_id": i, "fit_flags": reasons_json(f), "checked_for": key} for i, f in flags.items()])
            conn.commit()
            last = jobs[-1]["id"]
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()


def check(wait: bool = False) -> bool:
    """Check this account's unchecked jobs against its preferences. True while that is still going on.

    A few are done on the spot; a whole library takes a while on a small server, so it is done in the
    background, newest jobs first, unless `wait`. Without a resume or roles there is nothing to check against."""
    uid = acting()
    if uid is None:
        return False
    from core.ai import keys as ai_keys
    from core.services.fit_rules import fit_context
    try:
        profile, resume, matcher = fit_context()
        if not matcher:
            return False
        key = checked_for(profile, resume)
        with _lock:
            going = _working.get(uid)
        if going and going.is_alive():
            if not wait:
                return True
            going.join(600)
        conn = _conn()
        try:
            with conn.cursor() as cur:
                cur.execute(f"SELECT COUNT(*) FROM (SELECT 1 {_TODO}{visible('j', uid)} LIMIT %s) t", (uid, key, INLINE + 1))
                todo = cur.fetchone()[0]
            conn.rollback()
        finally:
            conn.close()
        if not todo:
            return False
        if wait or todo <= INLINE:
            _check_all(uid, profile, resume, matcher, key)
            return False

        def work():
            try:
                with ai_keys.acting_as(uid):
                    _check_all(uid, profile, resume, matcher, key)
            except Exception as e:
                logger.error("[my_jobs] checking jobs failed: %s", type(e).__name__)
        with _lock:
            if not (_working.get(uid) and _working[uid].is_alive()):
                _working[uid] = threading.Thread(target=work, daemon=True, name=f"fit-{uid}")
                _working[uid].start()
        return True
    except errors.UndefinedColumn:
        return False  # before migrations 028 and 029
    except Exception as e:
        logger.error("[my_jobs] could not check jobs: %s", type(e).__name__)
        return False
