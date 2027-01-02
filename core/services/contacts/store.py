"""Database side of the contact finder: searches, contacts, drafts,
opt-outs and the PRD limits. Every read checks the record belongs to the
caller."""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import secrets
from typing import Optional

from psycopg2 import errors
from psycopg2.extras import RealDictCursor

from core.services import my_jobs

LIMITS = {
    "searches_per_day": int(os.getenv("CONTACT_SEARCHES_PER_DAY", "10")),
    "drafts_per_day": int(os.getenv("CONTACT_DRAFTS_PER_DAY", "20")),
    "sends_per_day": int(os.getenv("CONTACT_EMAILS_PER_DAY", "15")),
    "emails_per_contact": 2,          # one first email and one follow-up
    "users_per_contact_7d": 3,
}


def _conn():
    from core.services.auth_service import db_conn
    return db_conn()


def email_hash(email: str) -> str:
    key = (os.getenv("SECRET_KEY") or "applyr-dev-key").encode()
    return hmac.new(key, (email or "").strip().lower().encode(), hashlib.sha256).hexdigest()


# ── opt-outs ──────────────────────────────────────────────────────────────────
def is_suppressed(email: str) -> bool:
    with _conn() as c, c.cursor() as cur:
        cur.execute("SELECT 1 FROM email_suppressions WHERE email_hash=%s", (email_hash(email),))
        return cur.fetchone() is not None


def suppressed_checker():
    """A cached is_suppressed for one search (one query per address)."""
    seen: dict[str, bool] = {}

    def check(email: str) -> bool:
        e = (email or "").lower()
        if e not in seen:
            try:
                seen[e] = is_suppressed(e)
            except Exception:
                seen[e] = False
        return seen[e]
    return check


def request_opt_out(email: str) -> str:
    token = secrets.token_urlsafe(24)
    with _conn() as c, c.cursor() as cur:
        cur.execute("INSERT INTO opt_out_requests (token, email_hash) VALUES (%s, %s)", (token, email_hash(email)))
        c.commit()
    return token


def suppress(email: str) -> None:
    """Never show or draft to this address again. What others already stored stays until it is confirmed."""
    with _conn() as c, c.cursor() as cur:
        cur.execute("INSERT INTO email_suppressions (email_hash) VALUES (%s) ON CONFLICT DO NOTHING", (email_hash(email),))
        c.commit()


def confirm_opt_out(token: str) -> bool:
    with _conn() as c, c.cursor() as cur:
        cur.execute("UPDATE opt_out_requests SET confirmed_at=NOW() WHERE token=%s AND confirmed_at IS NULL "
                    "AND created_at > NOW() - INTERVAL '7 days' RETURNING email_hash", (token,))
        row = cur.fetchone()
        if not row:
            return False
        cur.execute("INSERT INTO email_suppressions (email_hash) VALUES (%s) ON CONFLICT DO NOTHING", (row[0],))
        c.commit()
    _purge_suppressed(row[0])  # forget it wherever any user's results stored it
    return True


def _purge_suppressed(h: str):
    """Remove a suppressed address from stored results (hash compared in Python)."""
    with _conn() as c, c.cursor() as cur:
        cur.execute("SELECT id, email FROM contact_emails")
        ids = [i for i, e in cur.fetchall() if email_hash(e) == h]
        if ids:
            cur.execute("DELETE FROM contact_emails WHERE id = ANY(%s)", (ids,))
        cur.execute("UPDATE outreach SET to_email='[opted out]', body='' WHERE email_hash=%s AND state IN ('draft','opened')", (h,))
        c.commit()


# ── searches ──────────────────────────────────────────────────────────────────
def purge_expired():
    with _conn() as c, c.cursor() as cur:
        cur.execute("DELETE FROM contact_searches WHERE expires_at < NOW()")
        cur.execute("DELETE FROM contacts WHERE expires_at < NOW()")
        c.commit()


def searches_today(user_id: Optional[int]) -> int:
    with _conn() as c, c.cursor() as cur:
        # to_jsonb: rows made before migration 035 have no "auto" and count as the person's own.
        cur.execute("SELECT COUNT(*) FROM contact_searches s WHERE user_id IS NOT DISTINCT FROM %s "
                    "AND created_at > NOW() - INTERVAL '1 day' AND NOT COALESCE((to_jsonb(s)->>'auto')::boolean, FALSE)", (user_id,))
        return cur.fetchone()[0]


def auto_searches_today(user_id: Optional[int]) -> int:
    with _conn() as c, c.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM contact_searches WHERE user_id IS NOT DISTINCT FROM %s AND auto "
                    "AND created_at > NOW() - INTERVAL '1 day'", (user_id,))
        return cur.fetchone()[0]


def create_search(user_id: Optional[int], *, job_id=None, source_url=None, title="", company="", domain="", auto=False) -> str:
    sid = secrets.token_urlsafe(12)
    with _conn() as c, c.cursor() as cur:
        cur.execute("INSERT INTO contact_searches (id, user_id, job_id, source_url, title, company, domain, progress) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s,%s)", (sid, user_id, job_id, source_url, title, company, domain, "Starting"))
        if auto:
            cur.execute("UPDATE contact_searches SET auto = TRUE WHERE id = %s", (sid,))
        c.commit()
    return sid


def set_progress(sid: str, text: str):
    with _conn() as c, c.cursor() as cur:
        cur.execute("UPDATE contact_searches SET progress=%s WHERE id=%s", (text[:200], sid))
        c.commit()


def fail_search(sid: str, error: str):
    with _conn() as c, c.cursor() as cur:
        cur.execute("UPDATE contact_searches SET status='failed', error=%s, finished_at=NOW() WHERE id=%s", (error[:300], sid))
        c.commit()


def finish_search(sid: str, user_id: Optional[int], result: dict) -> dict:
    """Save the people found; add their contact ids to the result."""
    job_id = (result.get("job") or {}).get("job_id")
    with _conn() as c, c.cursor() as cur:
        entries = ([result["contact"]] if result.get("contact") else []) + list(result.get("alternates") or [])
        for rank_, e in enumerate(entries):
            cur.execute("INSERT INTO contacts (user_id, search_id, job_id, name, role, match_score, rank) "
                        "VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id",
                        (user_id, sid, job_id, e["name"], e.get("role"), e.get("score", 0), rank_))
            e["id"] = cur.fetchone()[0]
            em = e.get("email")
            if em:
                cur.execute("INSERT INTO contact_emails (contact_id, email, status, provider) VALUES (%s,%s,%s,%s)",
                            (e["id"], em["email"], em["status"], em.get("source")))
            for ev in e.get("evidence") or []:
                cur.execute("INSERT INTO contact_evidence (contact_id, source_url, claim) VALUES (%s,%s,%s)",
                            (e["id"], ev.get("source_url"), ev.get("claim")))
        fb = (result.get("fallback") or {}).get("inbox")
        if fb:  # a published hiring inbox gets a contact row too, so it can be drafted to
            cur.execute("INSERT INTO contacts (user_id, search_id, job_id, name, role, match_score, rank) "
                        "VALUES (%s,%s,%s,%s,%s,0,99) RETURNING id",
                        (user_id, sid, job_id, f"{result.get('job', {}).get('company') or 'Company'} hiring team", "Hiring inbox"))
            fb["contact_id"] = cur.fetchone()[0]
            cur.execute("INSERT INTO contact_emails (contact_id, email, status, provider) VALUES (%s,%s,'published',%s)",
                        (fb["contact_id"], fb["email"], fb.get("source")))
        cur.execute("UPDATE contact_searches SET status='done', progress='Done', result_json=%s, domain=%s, "
                    "finished_at=NOW() WHERE id=%s", (json.dumps(result), result.get("domain"), sid))
        c.commit()
    return result


def get_search(sid: str, user_id: Optional[int]) -> Optional[dict]:
    with _conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT id, job_id, status, progress, result_json, error, created_at, finished_at FROM contact_searches "
                    "WHERE id=%s AND user_id IS NOT DISTINCT FROM %s", (sid, user_id))
        row = cur.fetchone()
    if not row:
        return None
    d = dict(row)
    d["result"] = json.loads(d.pop("result_json")) if d.get("result_json") else None
    for k in ("created_at", "finished_at"):
        d[k] = d[k].isoformat() if d.get(k) else None
    return d


def latest_for_job(job_id: int, user_id: Optional[int]) -> Optional[dict]:
    with _conn() as c, c.cursor() as cur:
        cur.execute("SELECT id FROM contact_searches WHERE job_id=%s AND user_id IS NOT DISTINCT FROM %s AND status='done' "
                    "AND expires_at > NOW() ORDER BY created_at DESC LIMIT 1", (job_id, user_id))
        row = cur.fetchone()
    return get_search(row[0], user_id) if row else None


def ready_to_contact(user_id: Optional[int], limit: int = 30) -> list[dict]:
    """Jobs still open whose search found someone, newest search per job, until this person
    has written to anyone found for it."""
    with _conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""
            SELECT s.id, s.job_id, s.status, s.progress, s.error, s.result_json, j.title, j.company, j.url, j.fit_score
            FROM (SELECT DISTINCT ON (job_id) * FROM contact_searches
                  WHERE user_id IS NOT DISTINCT FROM %s AND status = 'done' AND job_id IS NOT NULL
                    AND created_at > NOW() - INTERVAL '14 days' ORDER BY job_id, created_at DESC) s
            JOIN """ + my_jobs.source("j", user_id) + """ ON j.id = s.job_id AND j.closed_at IS NULL AND j.hidden_at IS NULL
            WHERE NOT EXISTS (SELECT 1 FROM outreach o JOIN contacts ct ON ct.id = o.contact_id
                              WHERE ct.job_id = s.job_id AND o.user_id IS NOT DISTINCT FROM %s
                                AND o.state IN ('sent', 'replied', 'bounced'))
            ORDER BY j.fit_score DESC NULLS LAST, s.created_at DESC LIMIT %s""", (user_id, user_id, limit))
        rows = [dict(r) for r in cur.fetchall()]
    out = []
    for r in rows:
        res = json.loads(r.pop("result_json") or "{}")
        if res.get("contact") or res.get("linkedin_people") or (res.get("fallback") or {}).get("inbox"):
            job = {k: r.pop(k) for k in ("title", "company", "url", "fit_score")}
            out.append({**r, "result": res, "saved_job": {"id": r["job_id"], **job}})
    return out


# ── sending ───────────────────────────────────────────────────────────────────
def sent_today(user_id: Optional[int]) -> int:
    with _conn() as c, c.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM outreach WHERE user_id IS NOT DISTINCT FROM %s AND sent_at > NOW() - INTERVAL '1 day'", (user_id,))
        return cur.fetchone()[0]


def claim_send(oid: int, user_id: Optional[int], subject: str, body: str) -> bool:
    """Mark a draft sent before sending it, so a double click can't send it twice."""
    with _conn() as c, c.cursor() as cur:
        cur.execute("UPDATE outreach SET state='sent', sent_at=NOW(), updated_at=NOW(), subject=%s, body=%s "
                    "WHERE id=%s AND user_id IS NOT DISTINCT FROM %s AND state IN ('draft','opened')", (subject, body, oid, user_id))
        c.commit()
        return cur.rowcount == 1


def unclaim_send(oid: int, user_id: Optional[int]) -> None:
    with _conn() as c, c.cursor() as cur:
        cur.execute("UPDATE outreach SET state='draft', sent_at=NULL, updated_at=NOW() "
                    "WHERE id=%s AND user_id IS NOT DISTINCT FROM %s AND state='sent'", (oid, user_id))
        c.commit()


# ── contacts and drafts ───────────────────────────────────────────────────────
def get_contact(contact_id: int, user_id: Optional[int]) -> Optional[dict]:
    with _conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("""SELECT ct.id, ct.name, ct.role, ct.match_score, ct.search_id, ct.job_id, ct.reported,
                              ce.email, ce.status, s.title, s.company, s.result_json
                       FROM contacts ct JOIN contact_searches s ON s.id = ct.search_id
                       LEFT JOIN contact_emails ce ON ce.contact_id = ct.id
                       WHERE ct.id=%s AND ct.user_id IS NOT DISTINCT FROM %s AND ct.expires_at > NOW()""", (contact_id, user_id))
        row = cur.fetchone()
    if not row:
        return None
    d = dict(row)
    res = json.loads(d.pop("result_json") or "{}")
    d["job_text"] = ((res.get("job") or {}).get("text") or "")
    d["funding"] = res.get("funding")
    d["evidence"] = next((e.get("evidence") for e in [res.get("contact") or {}] + (res.get("alternates") or [])
                          if e.get("id") == contact_id), [])
    return d


def report_contact(contact_id: int, user_id: Optional[int], what: str) -> bool:
    with _conn() as c, c.cursor() as cur:
        cur.execute("UPDATE contacts SET reported=TRUE WHERE id=%s AND user_id IS NOT DISTINCT FROM %s", (contact_id, user_id))
        ok = cur.rowcount > 0
        if ok and what == "address":
            cur.execute("UPDATE contact_emails SET status='invalid' WHERE contact_id=%s", (contact_id,))
        c.commit()
    return ok


_WENT = "state IN ('sent', 'replied', 'bounced')"  # a draft nobody sent counts for nothing


def draft_block_reason(user_id: Optional[int], email: str) -> Optional[str]:
    h = email_hash(email)
    with _conn() as c, c.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM outreach WHERE user_id IS NOT DISTINCT FROM %s AND created_at > NOW() - INTERVAL '1 day'", (user_id,))
        if cur.fetchone()[0] >= LIMITS["drafts_per_day"]:
            return f"You've made {LIMITS['drafts_per_day']} drafts today. Try again tomorrow."
        cur.execute(f"SELECT COUNT(*) FROM outreach WHERE user_id IS NOT DISTINCT FROM %s AND email_hash=%s AND {_WENT}", (user_id, h))
        if cur.fetchone()[0] >= LIMITS["emails_per_contact"]:
            return "You've already written to this person twice (a first email and a follow-up)."
        cur.execute("SELECT COUNT(DISTINCT user_id) FROM outreach WHERE email_hash=%s AND user_id IS DISTINCT FROM %s "
                    f"AND created_at > NOW() - INTERVAL '7 days' AND (state = 'opened' OR {_WENT})", (h, user_id))
        if cur.fetchone()[0] >= LIMITS["users_per_contact_7d"]:
            return "Several Applyr users have written to this person this week. Try them later or use the careers page."
    return None


def previous_outreach(user_id: Optional[int], email: str) -> int:
    with _conn() as c, c.cursor() as cur:
        cur.execute(f"SELECT COUNT(*) FROM outreach WHERE user_id IS NOT DISTINCT FROM %s AND email_hash=%s AND {_WENT}", (user_id, email_hash(email)))
        return cur.fetchone()[0]


def unsent_draft(user_id: Optional[int], contact_id: int, email: str, kind: str) -> Optional[dict]:
    """The draft this person already has for the contact, with their edits."""
    with _conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT id, subject, body FROM outreach WHERE user_id IS NOT DISTINCT FROM %s AND contact_id=%s AND email_hash=%s "
                    "AND kind=%s AND state IN ('draft','opened') AND COALESCE(body, '') <> '' ORDER BY id DESC LIMIT 1",
                    (user_id, contact_id, email_hash(email), kind))
        row = cur.fetchone()
    return dict(row) if row else None


def create_outreach(user_id: Optional[int], contact_id: int, to_email: str, subject: str, body: str, kind: str) -> int:
    with _conn() as c, c.cursor() as cur:
        cur.execute("INSERT INTO outreach (user_id, contact_id, email_hash, to_email, subject, body, kind) "
                    "VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id",
                    (user_id, contact_id, email_hash(to_email), to_email, subject, body, kind))
        oid = cur.fetchone()[0]
        c.commit()
        try:  # the contact is deleted after a while, the email stays
            cur.execute("UPDATE outreach o SET job_id = c.job_id, contact_name = c.name, company = s.company FROM contacts c "
                        "LEFT JOIN contact_searches s ON s.id = c.search_id WHERE c.id = o.contact_id AND o.id = %s", (oid,))
            c.commit()
        except errors.UndefinedColumn:  # before migration 040
            c.rollback()
    return oid


def update_outreach(oid: int, user_id: Optional[int], **fields) -> Optional[dict]:
    allowed = {k: v for k, v in fields.items() if k in ("subject", "body", "state")}
    if "state" in allowed and allowed["state"] not in ("draft", "opened", "sent", "replied", "bounced"):
        raise ValueError("unknown state")
    with _conn() as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        if allowed:
            sets = ", ".join(f"{k}=%s" for k in allowed) + ", updated_at=NOW()"
            if allowed.get("state") == "sent":
                sets += ", sent_at=COALESCE(sent_at, NOW()), replied_at=NULL"
            if allowed.get("state") == "replied":  # said by hand, when Gmail isn't read
                sets += ", sent_at=COALESCE(sent_at, NOW()), replied_at=COALESCE(replied_at, NOW())"
            # What was sent stays as it was sent, also when a late save of an edit arrives.
            only = " AND state IN ('draft','opened')" if allowed.keys() & {"subject", "body"} or allowed.get("state") in ("draft", "opened") else ""
            cur.execute(f"UPDATE outreach SET {sets} WHERE id=%s AND user_id IS NOT DISTINCT FROM %s{only}",
                        (*allowed.values(), oid, user_id))
            if allowed.get("state") == "bounced":  # a bounce marks the stored address invalid
                cur.execute("UPDATE contact_emails SET status='invalid' WHERE contact_id=(SELECT contact_id FROM outreach WHERE id=%s)", (oid,))
            c.commit()
        cur.execute("SELECT id, contact_id, to_email, subject, body, kind, state, created_at, sent_at FROM outreach "
                    "WHERE id=%s AND user_id IS NOT DISTINCT FROM %s", (oid, user_id))
        row = cur.fetchone()
    if not row:
        return None
    d = dict(row)
    for k in ("created_at", "sent_at"):
        d[k] = d[k].isoformat() if d.get(k) else None
    return d


def delete_user_data(user_id: Optional[int]) -> int:
    with _conn() as c, c.cursor() as cur:
        cur.execute("DELETE FROM outreach WHERE user_id IS NOT DISTINCT FROM %s", (user_id,))
        n = cur.rowcount
        cur.execute("DELETE FROM contact_searches WHERE user_id IS NOT DISTINCT FROM %s", (user_id,))
        n += cur.rowcount
        c.commit()
    return n
