"""Follow-up tracker that fills itself from Gmail (PRD phase 3).

Applyr opens outreach in Gmail's compose window and the user presses Send, so
Applyr never sees the sent message. With the gmail.metadata permission (headers
only, never message bodies) this module reads the From / To / Subject / Date
headers of recent Sent and Inbox mail and moves each outreach along:

- draft or opened -> sent      a Sent message to that address after the draft was made
- sent            -> replied   an Inbox message from that address after it was sent
- sent            -> bounced   a delivery failure naming that address (X-Failed-Recipients)

The matching is a pure function so it can be tested without Gmail.
"""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import getaddresses, parsedate_to_datetime

logger = logging.getLogger(__name__)

FOLLOW_UP_AFTER_DAYS = 5      # nudge when a sent email has had no reply for this long
UNSENT_AFTER_HOURS = 24       # a draft not sent for a day is listed as "not sent yet"
LOOKBACK_DAYS = 60            # outreach older than this is no longer tracked


@dataclass
class Header:
    """The headers of one Gmail message (no body)."""
    id: str
    date: datetime
    sender: str = ""          # From address, lower case
    recipients: tuple = ()    # To / Cc addresses, lower case
    subject: str = ""
    failed: tuple = ()        # X-Failed-Recipients, lower case


def addresses(*values: str) -> tuple:
    vals = [v for v in values if v and v.strip()]
    return tuple(a.lower() for _n, a in getaddresses(vals) if "@" in a) if vals else ()


def header_from_gmail(msg: dict) -> Header | None:
    """Build a Header from a messages.get(format='metadata') result."""
    hs = {h.get("name", "").lower(): h.get("value", "") for h in (msg.get("payload") or {}).get("headers", [])}
    when = None
    if msg.get("internalDate"):
        when = datetime.fromtimestamp(int(msg["internalDate"]) / 1000, timezone.utc)
    elif hs.get("date"):
        try:
            when = parsedate_to_datetime(hs["date"])
        except (TypeError, ValueError):
            when = None
    if when is None:
        return None
    sender = addresses(hs.get("from", ""))
    return Header(id=msg.get("id", ""), date=when, sender=sender[0] if sender else "",
                  recipients=addresses(hs.get("to", ""), hs.get("cc", "")),
                  subject=hs.get("subject", ""),
                  failed=tuple(a.strip().lower() for a in re.split(r"[,\s]+", hs.get("x-failed-recipients", "")) if "@" in a))


def _aware(dt) -> datetime | None:
    if dt is None:
        return None
    if isinstance(dt, str):
        dt = datetime.fromisoformat(dt.replace("Z", "+00:00"))
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def match(outreach: list[dict], sent: list[Header], inbox: list[Header]) -> list[dict]:
    """State changes for outreach rows: [{id, state, sent_at?, replied_at?, reply_subject?}].

    An outreach row needs id, to_email, state, created_at and sent_at. Only the
    exact address counts: a reply from someone else at the same company could be
    an automated or unrelated email, so it is not taken as a reply."""
    changes = []
    for o in outreach:
        to = (o.get("to_email") or "").strip().lower()
        if "@" not in to or o.get("state") in ("replied", "bounced"):
            continue
        created = _aware(o.get("created_at"))
        sent_at = _aware(o.get("sent_at"))
        state = o.get("state")
        change = {}
        if state in ("draft", "opened"):
            hits = sorted((h for h in sent if to in h.recipients and created and h.date >= created - timedelta(minutes=5)),
                          key=lambda h: h.date)
            if hits:
                sent_at = hits[0].date
                state = "sent"
                change.update(state="sent", sent_at=sent_at)
        if state == "sent" and sent_at:
            bounce = next((h for h in inbox if to in h.failed and h.date >= sent_at), None)
            if bounce:
                change.update(state="bounced")
            else:
                reply = min((h for h in inbox if h.sender == to and h.date > sent_at), key=lambda h: h.date, default=None)
                if reply:
                    change.update(state="replied", replied_at=reply.date, reply_subject=reply.subject[:300])
        if change:
            changes.append({"id": o["id"], **change})
    return changes


def summarise(outreach: list[dict], now: datetime | None = None) -> dict:
    """What Today shows: replies, follow-ups due, and drafts never sent."""
    now = now or datetime.now(timezone.utc)
    by_email = {}
    for o in outreach:
        by_email.setdefault((o.get("to_email") or "").lower(), []).append(o)
    replies, due, unsent = [], [], []
    for o in outreach:
        sent_at, created = _aware(o.get("sent_at")), _aware(o.get("created_at"))
        if o.get("state") == "replied":
            replies.append(o)
        elif o.get("state") == "sent" and sent_at and now - sent_at >= timedelta(days=FOLLOW_UP_AFTER_DAYS):
            later = [x for x in by_email[(o.get("to_email") or "").lower()]
                     if x is not o and _aware(x.get("created_at")) and _aware(x.get("created_at")) > sent_at]
            if not later:  # a follow-up was already drafted or sent
                due.append({**o, "days_waiting": (now - sent_at).days})
        elif o.get("state") in ("draft", "opened") and created and now - created >= timedelta(hours=UNSENT_AFTER_HOURS):
            unsent.append(o)
    key = lambda o: _aware(o.get("replied_at") or o.get("sent_at") or o.get("created_at")) or now
    return {"replies": sorted(replies, key=key, reverse=True)[:20],
            "follow_ups_due": sorted(due, key=lambda o: -o["days_waiting"])[:20],
            "not_sent": sorted(unsent, key=key)[:20]}


# ── Database + Gmail ────────────────────────────────────────────────────────

_OUTREACH_COLS = ("o.id, o.contact_id, o.to_email, o.subject, o.kind, o.state, o.created_at, o.sent_at, "
                  "o.replied_at, o.reply_subject, c.name AS contact_name, c.role AS contact_role, c.job_id")


def _conn(autocommit: bool = False):
    from core.services.auth_service import db_conn
    return db_conn(autocommit=autocommit)


def load_outreach(user_id) -> list[dict]:
    from psycopg2.extras import RealDictCursor
    with _conn(autocommit=True) as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute(f"SELECT {_OUTREACH_COLS}, j.title AS job_title, j.company AS job_company "
                    "FROM outreach o LEFT JOIN contacts c ON c.id = o.contact_id "
                    "LEFT JOIN jobs j ON j.id = c.job_id "
                    "WHERE o.user_id IS NOT DISTINCT FROM %s AND o.created_at > NOW() - make_interval(days => %s) "
                    "AND o.to_email <> '[opted out]' ORDER BY o.created_at DESC", (user_id, LOOKBACK_DAYS))
        return [dict(r) for r in cur.fetchall()]


def _save(user_id, changes: list[dict]) -> None:
    with _conn() as c, c.cursor() as cur:
        for ch in changes:
            sets, vals = ["state=%s", "updated_at=NOW()"], [ch["state"]]
            for k in ("sent_at", "replied_at", "reply_subject"):
                if k in ch:
                    sets.append(f"{k}=COALESCE({k}, %s)")
                    vals.append(ch[k])
            cur.execute(f"UPDATE outreach SET {', '.join(sets)} WHERE id=%s AND user_id IS NOT DISTINCT FROM %s",
                        (*vals, ch["id"], user_id))
            if ch["state"] == "bounced":  # same rule as marking a bounce by hand
                cur.execute("UPDATE contact_emails SET status='invalid' WHERE contact_id="
                            "(SELECT contact_id FROM outreach WHERE id=%s)", (ch["id"],))
        cur.execute("UPDATE users SET gmail_replies_synced_at=NOW() WHERE id=%s", (user_id,))
        c.commit()


def sync(user_id) -> dict:
    """Read Sent and Inbox headers back to the oldest open outreach and apply the changes."""
    from core.services.gmail_service import get_gmail_service
    gmail = get_gmail_service()
    status = gmail.get_status(user_id)
    if status.get("status") != "connected":
        return {"ok": False, "reason": "gmail_not_connected"}
    if not status.get("can_read_replies"):
        return {"ok": False, "reason": "needs_permission"}
    rows = [o for o in load_outreach(user_id) if o["state"] not in ("replied", "bounced")]
    if not rows:
        _save(user_id, [])
        return {"ok": True, "checked": 0, "changes": []}
    since = min(_aware(o["created_at"]) for o in rows) - timedelta(minutes=5)
    sent = [h for h in (header_from_gmail(m) for m in gmail.list_headers(user_id, "SENT", since)) if h]
    inbox = [h for h in (header_from_gmail(m) for m in gmail.list_headers(user_id, "INBOX", since)) if h]
    changes = match(rows, sent, inbox)
    _save(user_id, changes)
    logger.info("[replies] user=%s checked %d outreach against %d sent / %d inbox headers: %d changes",
                user_id, len(rows), len(sent), len(inbox), len(changes))
    return {"ok": True, "checked": len(rows), "sent_headers": len(sent), "inbox_headers": len(inbox),
            "changes": [{"id": c["id"], "state": c["state"]} for c in changes]}


def view(user_id) -> dict:
    """Today's follow-up block for one user."""
    from core.services.gmail_service import get_gmail_service
    st = get_gmail_service().get_status(user_id)
    rows = load_outreach(user_id)
    synced = None
    try:
        with _conn() as c, c.cursor() as cur:
            cur.execute("SELECT gmail_replies_synced_at FROM users WHERE id=%s", (user_id,))
            r = cur.fetchone()
            synced = r[0].isoformat() if r and r[0] else None
    except Exception:
        pass
    out = summarise(rows)
    for k in out:
        out[k] = [{kk: (vv.isoformat() if isinstance(vv, datetime) else vv) for kk, vv in o.items()} for o in out[k]]
    return {"gmail": st.get("status"), "can_read_replies": bool(st.get("can_read_replies")),
            "synced_at": synced, "tracked": len(rows), **out}
