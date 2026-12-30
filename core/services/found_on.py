"""Where a job was found, in words a person would use, from its saved source records."""
from __future__ import annotations

import logging

from core.services.source_status import aware, site_name

logger = logging.getLogger(__name__)

# Hosts of company job boards: what is read there is one company's own list.
_BOARD_HOSTS = ("greenhouse.io", "lever.co", "myworkdayjobs.com", "ashbyhq.com",
                "workable.com", "recruitee.com", "bamboohr.com")
# Jobs a person added themselves have these in place of a site name.
_ADDED = {"manual_text": "a pasted job post", "uploaded_pdf": "an uploaded file"}


def describe(record: dict) -> dict:
    """The name and kind of one job_source_attributions row."""
    name, host = record.get("source_name"), (record.get("host") or "").lower()
    board = any(host == b or host.endswith("." + b) for b in _BOARD_HOSTS)
    return {"name": f"{name} careers page" if board and name else site_name(name, host),
            "through_search": (record.get("mode") or "").upper() == "SEARCH"}


def _main_id(job: dict) -> int:
    """Records are kept on the main copy of a job, so a duplicate looks there."""
    dup = job.get("is_duplicate_of")
    return int(dup) if dup not in (None, "", "0") else int(job["id"])


def _records(ids: list[int]) -> dict[int, list[dict]]:
    from psycopg2.extras import RealDictCursor
    from db.db_client import get_db
    db = get_db()
    conn = db._conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT canonical_job_id, source_id, source_name, host, mode, source_url, first_seen_at "
                        "FROM job_source_attributions WHERE canonical_job_id = ANY(%s) ORDER BY first_seen_at, id", (ids,))
            rows = cur.fetchall()
        conn.rollback()
    except Exception as e:  # the job is still worth showing without its record
        conn.rollback()
        logger.warning("[found_on] source records could not be read: %s", type(e).__name__)
        rows = []
    finally:
        db._put_conn(conn)
    out: dict[int, list[dict]] = {}
    for r in rows:
        out.setdefault(r["canonical_job_id"], []).append(r)
    return out


def add_found_on(jobs: list[dict]) -> None:
    """Set job["found_on"] on each job, with one query for all of them."""
    if not jobs:
        return
    records = _records(list({_main_id(j) for j in jobs}))
    for j in jobs:
        rows = records.get(_main_id(j))
        if rows:
            first, seen = rows[0], aware(rows[0]["first_seen_at"])
            url = first["source_url"] or ""
            j["found_on"] = {**describe(first),
                             "url": url if url.lower().startswith(("http://", "https://")) else None,
                             "first_seen": seen.isoformat() if seen else None,
                             "others": len({r["source_id"] for r in rows}) - 1}
        elif j.get("source"):
            j["found_on"] = {"name": _ADDED.get(j["source"]) or site_name(j["source"], j["source"]),
                             "through_search": False, "url": None, "first_seen": None, "others": 0}
        else:
            j["found_on"] = None
