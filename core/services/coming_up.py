"""Dates to turn up for: booked interviews and walk-ins still ahead."""
from __future__ import annotations

from datetime import date, datetime, timedelta, timezone

from psycopg2.extras import RealDictCursor

from core.services import my_jobs
from core.services.hiring_posts import read_dates
from core.services.auth_service import db_conn

MAX_ROWS = 10


def _day(value) -> date | None:
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).date()
    except ValueError:
        return None


def upcoming(user_id, today: date | None = None) -> dict:
    """{"interviews": [...], "walk_ins": [...]}, soonest first. Walk-ins leave out jobs your rules hide."""
    from db.db_client import get_db
    # The server runs on UTC; the dates are Indian ones.
    today = today or datetime.now(timezone(timedelta(hours=5, minutes=30))).date()
    with db_conn(autocommit=True) as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""SELECT i.id, i.stage, i.scheduled_at, i.application_id, j.title, j.company
                       FROM interviews i JOIN applications a ON a.id = i.application_id JOIN jobs j ON j.id = a.job_id
                       WHERE i.status = 'SCHEDULED' AND i.scheduled_at IS NOT NULL
                         AND a.user_id IS NOT DISTINCT FROM %s""", (user_id,))
        booked = [(d, dict(r)) for r in cur.fetchall() if (d := _day(r["scheduled_at"])) and d >= today]
        cur.execute(f"""SELECT id, title, company, location, jd_text FROM {my_jobs.source()}
                        WHERE (source = 'walk_in' OR title ~* 'walk[- ]?in') AND {get_db().shown_where()}
                        ORDER BY id DESC LIMIT 200""")
        walk_ins = []
        for r in cur.fetchall():
            row = dict(r)
            dates = [d for d in read_dates(f"{row['title']} {row.pop('jd_text') or ''}", today) if d >= today]
            if dates:
                walk_ins.append((dates[0], {**row, "on": dates[0].isoformat(), "until": dates[-1].isoformat()}))
    soonest = lambda rows: [r for _, r in sorted(rows, key=lambda x: x[0])][:MAX_ROWS]
    return {"interviews": soonest(booked), "walk_ins": soonest(walk_ins)}
