from __future__ import annotations
import json
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional
import psycopg2
from psycopg2.extras import RealDictCursor
from core.services.application_service import NotFoundError, _resolve_database_url, _now

ALLOWED_TYPES = {"POST_APPLICATION","POST_SCREENING","POST_INTERVIEW","POST_OFFER"}
ALLOWED_CHANNELS = {"EMAIL","LINKEDIN","OTHER"}
ALLOWED_STATUS = {"DRAFT","REVIEW","APPROVED","SENT","CANCELLED"}

def _conn():
    return psycopg2.connect(_resolve_database_url())

class FollowUpService:
    def create(self, application_id: int, follow_up_type: str="POST_APPLICATION", channel: str="EMAIL", scheduled_at: Optional[str]=None, subject: Optional[str]=None, message_preview: Optional[str]=None, user_id: Optional[int]=None) -> Dict[str,Any]:
        if follow_up_type not in ALLOWED_TYPES:
            raise ValueError(f"Invalid follow_up_type {follow_up_type}")
        if channel not in ALLOWED_CHANNELS:
            raise ValueError(f"Invalid channel {channel}")
        if message_preview and len(message_preview) > 2000:
            raise ValueError("message_preview too long")
        conn=_conn()
        try:
            with conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute("SELECT id FROM applications WHERE id=%s AND user_id IS NOT DISTINCT FROM %s FOR UPDATE", (application_id, user_id))
                    if not cur.fetchone():
                        raise NotFoundError("Application not found")
                    cur.execute("INSERT INTO follow_ups (application_id, follow_up_type, channel, status, scheduled_at, subject, message_preview, created_at, updated_at, user_id) VALUES (%s,%s,%s,'DRAFT',%s,%s,%s,%s,%s,%s) RETURNING *",
                                (application_id, follow_up_type, channel, scheduled_at, subject, message_preview, _now(), _now(), user_id))
                    row=cur.fetchone()
                    # No event yet — only when sent
            return dict(row)
        finally:
            conn.close()

    @staticmethod
    def suggest(application_id: int, user_id: Optional[int]=None) -> Dict[str,str]:
        """{subject, message_preview, follow_up_type}: a first version in the person's own facts, to edit."""
        from core.services.application_service import get_application_service
        from core.services.contacts.drafts import _proof, resume_facts
        app = get_application_service().detail(application_id, user_id)
        if not app:
            raise NotFoundError("Application not found")
        title, company = app.get("job_title_snapshot") or "the", app.get("company_snapshot") or "your company"
        facts = resume_facts(user_id)
        met = app["column"] in ("interview", "offer")
        sent = app.get("submitted_at")
        from core.services.interview_store_service import get_interview_store_service
        rows = get_interview_store_service().list_for_application(application_id, user_id)
        now = _now()
        ahead = met and any(r["status"] == "SCHEDULED" and (not r["scheduled_at"] or r["scheduled_at"] > now) for r in rows) \
            and not any(r["status"] == "COMPLETED" for r in rows)
        opening = (f"I'm looking forward to our interview for the {title} role at {company}." if ahead else f"Thank you for your time talking about the {title} role at {company}." if met else
                   f"I applied for the {title} role at {company}{f' on {sent.day} {sent:%B}' if sent else ''} and wanted to check whether you need anything else from me.")
        lines = ["Hello,", "", opening, "", *([_proof(facts), ""] if not met and _proof(facts) else []),
                 "Is there anything I should prepare or bring?" if ahead else "Could you tell me what the next step is?" if met else "I'm still very interested. Is there an update you can share?",
                 "", "Thank you,", facts["name"] or ""]
        return {"follow_up_type": "POST_INTERVIEW" if met else "POST_APPLICATION",
                "subject": f"{title} role at {company}"[:200], "message_preview": "\n".join(lines).strip()[:2000]}

    def update(self, follow_up_id: int, user_id: Optional[int]=None, subject: Optional[str]=None, message: Optional[str]=None, status: Optional[str]=None) -> Dict[str,Any]:
        """Save the text, or say it was sent (SENT) or isn't wanted (CANCELLED). Applyr sends none of these itself."""
        if status not in (None, "SENT", "CANCELLED"):
            raise ValueError("Unknown status")
        if message is not None and len(message) > 2000:
            raise ValueError("The message is too long: 2,000 characters at most.")
        conn=_conn()
        try:
            with conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT t.* FROM follow_ups t JOIN applications a ON a.id = t.application_id "
                            "WHERE t.id=%s AND a.user_id IS NOT DISTINCT FROM %s FOR UPDATE OF t", (follow_up_id, user_id))
                r=cur.fetchone()
                if not r: raise NotFoundError("Follow-up not found")
                if r["status"] in ("SENT","CANCELLED"):
                    raise ValueError("This follow-up is already finished.")
                body = r["message_preview"] if message is None else message
                if status == "SENT" and not (body or "").strip():
                    raise ValueError("Write the message first, so you can see later what you said.")
                event=None
                if status == "SENT":
                    cur.execute("INSERT INTO application_events (application_id, event_type, timestamp, actor, payload) VALUES (%s,'follow_up_sent',%s,'user',%s) RETURNING id",
                                (r["application_id"], _now(), json.dumps({"follow_up_id": follow_up_id})))
                    event=cur.fetchone()["id"]
                cur.execute("UPDATE follow_ups SET subject=%s, message_preview=%s, status=%s, sent_at=%s, event_id=COALESCE(%s, event_id), updated_at=%s WHERE id=%s RETURNING *",
                            (r["subject"] if subject is None else subject[:200], body, status or r["status"], _now() if status == "SENT" else None, event, _now(), follow_up_id))
                return dict(cur.fetchone())
        finally:
            conn.close()

    def review(self, follow_up_id: int, user_id: Optional[int]=None) -> Dict[str,Any]:
        conn=_conn()
        try:
            with conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute("SELECT t.status FROM follow_ups t JOIN applications a ON a.id = t.application_id "
                                "WHERE t.id=%s AND a.user_id IS NOT DISTINCT FROM %s FOR UPDATE OF t", (follow_up_id, user_id))
                    r=cur.fetchone()
                    if not r: raise NotFoundError("Follow-up not found")
                    if r["status"] != "DRAFT":
                        raise ValueError(f"Cannot review from {r['status']}")
                    cur.execute("UPDATE follow_ups SET status='REVIEW', updated_at=%s WHERE id=%s RETURNING *", (_now(), follow_up_id))
                    row=cur.fetchone()
            return dict(row)
        finally:
            conn.close()

    def approve(self, follow_up_id: int, user_id: Optional[int]=None) -> Dict[str,Any]:
        conn=_conn()
        try:
            with conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute("SELECT t.status, t.application_id FROM follow_ups t JOIN applications a ON a.id = t.application_id "
                                "WHERE t.id=%s AND a.user_id IS NOT DISTINCT FROM %s FOR UPDATE OF t", (follow_up_id, user_id))
                    r=cur.fetchone()
                    if not r: raise NotFoundError("Follow-up not found")
                    if r["status"] != "REVIEW":
                        raise ValueError(f"Cannot approve from {r['status']}: must be REVIEW")
                    cur.execute("UPDATE follow_ups SET status='APPROVED', updated_at=%s WHERE id=%s RETURNING *", (_now(), follow_up_id))
                    row=cur.fetchone()
            return dict(row)
        finally:
            conn.close()

    def mark_sent(self, follow_up_id: int, user_id: Optional[int]=None) -> Dict[str,Any]:
        conn=_conn()
        try:
            with conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute("SELECT t.status, t.application_id FROM follow_ups t JOIN applications a ON a.id = t.application_id "
                                "WHERE t.id=%s AND a.user_id IS NOT DISTINCT FROM %s FOR UPDATE OF t", (follow_up_id, user_id))
                    r=cur.fetchone()
                    if not r: raise NotFoundError("Follow-up not found")
                    if r["status"] != "APPROVED":
                        raise ValueError("Must be APPROVED before SENT")
                    cur.execute("UPDATE follow_ups SET status='SENT', sent_at=%s, updated_at=%s WHERE id=%s RETURNING *", (_now(), _now(), follow_up_id))
                    row=cur.fetchone()
                    cur.execute("INSERT INTO application_events (application_id, event_type, timestamp, actor, payload) VALUES (%s,'follow_up_sent',%s,'user',%s)",
                                (r["application_id"], _now(), json.dumps({"follow_up_id": follow_up_id})[:2000]))
                    # Link event
                    cur.execute("SELECT currval(pg_get_serial_sequence('application_events','id'))")
                    eid=cur.fetchone()["currval"]
                    cur.execute("UPDATE follow_ups SET event_id=%s WHERE id=%s", (eid, follow_up_id))
            return dict(row)
        finally:
            conn.close()

    def list_for_application(self, application_id: int, user_id: Optional[int]=None) -> List[Dict[str,Any]]:
        conn=_conn()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT 1 FROM applications WHERE id=%s AND user_id IS NOT DISTINCT FROM %s", (application_id, user_id))
                if not cur.fetchone():
                    raise NotFoundError("Application not found")
                cur.execute("SELECT * FROM follow_ups WHERE application_id=%s ORDER BY created_at ASC", (application_id,))
                return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()

_service=None
def get_follow_up_service():
    global _service
    if _service is None:
        _service=FollowUpService()
    return _service
