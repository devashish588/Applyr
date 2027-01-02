"""The emails a person wrote with Applyr: to whom, about which job, what they said and what came back.

They come from two places: emails to a found contact (outreach) and the drafts a
discovery run writes for a job's own address (job_drafts).
"""
from __future__ import annotations

from typing import Optional

from psycopg2 import errors
from psycopg2.extras import RealDictCursor

from core.services.auth_service import db_conn

MAX_ROWS = 200

_SQL = """
    SELECT o.id, 'contact' AS kind, o.to_email, o.contact_name AS name, COALESCE(j.company, o.company) AS company, j.title, o.job_id,
           o.subject, o.body, o.state, COALESCE(o.sent_at, o.updated_at) AS at, o.replied_at
    FROM outreach o LEFT JOIN jobs j ON j.id = o.job_id
    WHERE o.user_id IS NOT DISTINCT FROM %(uid)s AND o.state IN ('sent', 'replied', 'bounced') AND (%(job)s IS NULL OR o.job_id = %(job)s)
    UNION ALL
    SELECT d.job_id, 'job', j.hr_email, NULL, j.company, j.title, d.job_id, d.email_subject, d.email_body, 'sent', COALESCE(d.sent_at, d.updated_at), NULL
    FROM job_drafts d JOIN jobs j ON j.id = d.job_id
    WHERE d.user_id IS NOT DISTINCT FROM %(uid)s AND d.status = 'sent' AND (%(job)s IS NULL OR d.job_id = %(job)s)
    ORDER BY at DESC NULLS LAST LIMIT %(most)s"""


def sent(user_id: Optional[int], job_id: Optional[int] = None) -> Optional[list[dict]]:
    """Newest first. None before migration 040."""
    try:
        with db_conn(autocommit=True) as c, c.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(_SQL, {"uid": user_id, "job": job_id, "most": MAX_ROWS})
            rows = [dict(r) for r in cur.fetchall()]
    except (errors.UndefinedColumn, errors.UndefinedTable):
        return None
    for r in rows:
        for k in ("at", "replied_at"):
            r[k] = r[k].isoformat() if r[k] else None
    return rows
