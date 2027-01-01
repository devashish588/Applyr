"""After a run: look for the hiring contact of the best new jobs, so they are ready to write to.

One job per company, the best scores first. The daily limit keeps the web search
inside its free allowance (each company takes up to about five searches).
"""
from __future__ import annotations

import contextvars
import logging
import os
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Callable

from psycopg2.extras import RealDictCursor

from core.services import my_jobs
from core.services.contacts import drafts, finder, job_reader, linkedin, store

logger = logging.getLogger(__name__)
PER_RUN = int(os.getenv("CONTACTS_PER_RUN", "10"))
PER_DAY = int(os.getenv("CONTACTS_PER_DAY", "10"))
MIN_SCORE = int(os.getenv("MIN_FIT_SCORE", "50"))
MAX_SECONDS = 360
WORKERS = 3
SKIP_COMPANY_DAYS = 30


def search(sid: str, user_id, info: job_reader.JobInfo, sender: str, progress: Callable[[str], None],
           extra=(), funding: dict | None = None) -> dict:
    """One whole search, saved under sid. `funding` marks a search for a startup that just raised money."""
    result = finder.run(info, progress=progress, suppressed=store.suppressed_checker(), extra=extra)
    if funding:
        result["funding"] = funding
    progress("Looking for LinkedIn profiles")
    linkedin.add_to(result, sender)
    return store.finish_search(sid, user_id, result)


def best_jobs(user_id: int, limit: int) -> list[dict]:
    """Open jobs that fit, whose company this person has not looked up or written to lately."""
    with store._conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(f"""
            SELECT j.id, j.title, j.company, j.location, j.url, j.jd_text FROM (
                SELECT DISTINCT ON (LOWER(company)) * FROM {my_jobs.source(uid=user_id)}
                WHERE fit_score >= %s AND (fit_flags IS NULL OR fit_flags = '[]') AND closed_at IS NULL
                  AND hidden_at IS NULL AND is_duplicate_of IS NULL AND (real_score IS NULL OR real_score >= 50)
                  AND COALESCE(company, '') NOT IN ('', 'Unknown', 'Company Not Extracted')
                ORDER BY LOWER(company), fit_score DESC, id DESC) j
            WHERE NOT EXISTS (SELECT 1 FROM contact_searches s WHERE s.user_id = %s AND LOWER(s.company) = LOWER(j.company)
                              AND s.created_at > NOW() - make_interval(days => %s))
            ORDER BY j.fit_score DESC, j.id DESC LIMIT %s""", (MIN_SCORE, user_id, SKIP_COMPANY_DAYS, limit))
        return [dict(r) for r in cur.fetchall()]


def after_run(user_id, emit: Callable[[str], None] = lambda text: None) -> int:
    """How many of the best jobs now have someone to contact. Never raises."""
    try:
        room = min(PER_RUN, PER_DAY - store.auto_searches_today(user_id)) if user_id is not None else 0
        jobs = best_jobs(user_id, room) if room > 0 else []
        if not jobs:
            return 0
        emit(f"Looking for the hiring contact at {len(jobs)} compan{'y' if len(jobs) == 1 else 'ies'}")
        sender = drafts.resume_facts(user_id)["name"]
    except Exception as e:  # migration 027 or 035 not run yet
        logger.warning("[contacts] automatic search skipped: %s", type(e).__name__)
        return 0
    stop = time.monotonic() + MAX_SECONDS

    def one(job) -> bool:
        if time.monotonic() > stop:
            return False
        sid = None
        try:
            info = job_reader.from_job_row(job)
            sid = store.create_search(user_id, job_id=info.job_id, source_url=info.url or None, title=info.title,
                                      company=info.company, domain=info.domain, auto=True)
            r = search(sid, user_id, info, sender, lambda text: None)
            return bool(r.get("contact") or r.get("linkedin_people") or (r.get("fallback") or {}).get("inbox"))
        except Exception as e:
            logger.warning("[contacts] automatic search failed: %s", type(e).__name__)
            if sid:
                try:
                    store.fail_search(sid, "The search failed. Try again.")
                except Exception:
                    pass
            return False

    with ThreadPoolExecutor(max_workers=WORKERS) as pool:  # each keeps this person's AI keys
        return sum(f.result() for f in [pool.submit(contextvars.copy_context().run, one, j) for j in jobs])
