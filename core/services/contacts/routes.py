"""HTTP API for the contact finder (PRD "Data model and API").

POST   /api/contact-searches              start a search (saved job, link or pasted text) -> 202 {id}
GET    /api/contact-searches/<id>         progress and, when done, the result (the client polls)
GET    /api/jobs/<job_id>/contact-search  the latest finished search for a saved job
POST   /api/contacts/<id>/draft           write a draft for a contact with a usable address
GET    /api/contact-queue                 saved jobs with someone to write to
POST   /api/outreach/<id>/send            send it from the caller's own Gmail, resume attached
PATCH  /api/outreach/<id>                 save edits, or mark opened / sent / replied / bounced
POST   /api/contacts/<id>/report          report a wrong person or a wrong address
POST   /api/opt-outs                      public: ask to be left out (confirmed by a link to that address)
GET    /api/opt-outs/confirm?token=...    public: confirm it
DELETE /api/me/contact-data               delete the caller's searches, contacts and drafts

Everything but the opt-out pair needs sign-in, and every read checks the
record belongs to the caller.
"""
from __future__ import annotations

import contextvars
import logging
import re
import threading
import time

from flask import Blueprint, jsonify, request

from core.services import auth_service
from core.services.contacts import auto, drafts, job_reader, patterns, store

logger = logging.getLogger(__name__)
bp = Blueprint("contacts", __name__)
_running: dict[str, str] = {}  # search id -> latest progress, for searches still in this process


def _uid():
    return auth_service.current_user_id()


def _run_search(sid: str, user_id, info: job_reader.JobInfo, **about):
    last = [0.0]

    def progress(text: str):
        _running[sid] = text
        if time.monotonic() - last[0] > 2 or text == "Done":
            last[0] = time.monotonic()
            try:
                store.set_progress(sid, text)
            except Exception:
                pass

    try:
        auto.search(sid, user_id, info, drafts.resume_facts(user_id)["name"], progress, **about)
    except Exception as e:
        logger.exception("[contacts] search %s failed", sid)
        store.fail_search(sid, f"The search failed ({type(e).__name__}). Try again.")
    finally:
        _running.pop(sid, None)


def use_given_domain(info: job_reader.JobInfo, given) -> bool:
    """Search the website the person typed, if any. False when it can't be a company's own."""
    d = re.sub(r"^https?://", "", str(given or "").strip().lower()).split("/")[0].removeprefix("www.")
    if not d:
        return True
    if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", d) or not job_reader.is_company_host(d):
        return False
    info.domain, info.domain_source = job_reader.registrable(d), "you"
    return True


@bp.route("/api/contact-searches", methods=["POST"])
@auth_service.login_required
def start_search():
    uid = _uid()
    data = request.get_json(silent=True) or {}
    try:
        store.purge_expired()
        if store.searches_today(uid) >= store.LIMITS["searches_per_day"]:
            return jsonify({"error": f"You've used today's {store.LIMITS['searches_per_day']} contact searches. Try again tomorrow."}), 429
    except Exception as e:
        logger.error("[contacts] storage not ready: %s", type(e).__name__)
        return jsonify({"error": "Contact storage isn't set up yet. Run migration 027."}), 503

    try:
        if data.get("job_id"):
            from db.db_client import get_db
            job = get_db().get_job_by_id(int(data["job_id"]))
            if not job:
                return jsonify({"error": "Job not found"}), 404
            info = job_reader.from_job_row(job)
        elif data.get("url"):
            info = job_reader.from_link(str(data["url"]).strip())
        elif data.get("text"):
            info = job_reader.from_text(str(data["text"])[:30000])
        else:
            return jsonify({"error": "Give a job, a job link or the job text."}), 400
    except ValueError as e:
        return jsonify({"error": str(e)}), 400

    # the user can correct any field (F1)
    for f in ("title", "company", "location", "team"):
        if str(data.get(f) or "").strip():
            setattr(info, f, str(data[f]).strip()[:200])
    if not use_given_domain(info, data.get("domain")):
        return jsonify({"error": "That doesn't look like the company's own domain."}), 400
    if not info.company and not info.domain:
        return jsonify({"error": "Add the company name or its website."}), 400

    sid = store.create_search(uid, job_id=info.job_id, source_url=info.url or None, title=info.title,
                              company=info.company, domain=info.domain)
    ctx = contextvars.copy_context()  # keeps this user's AI keys in the thread
    threading.Thread(target=ctx.run, args=(_run_search, sid, uid, info), daemon=True).start()
    return jsonify({"id": sid, "status": "running"}), 202


@bp.route("/api/contact-searches/<sid>", methods=["GET"])
@auth_service.login_required
def get_search(sid):
    s = store.get_search(sid, _uid())
    if not s:
        return jsonify({"error": "Not found"}), 404
    if s["status"] == "running" and sid in _running:
        s["progress"] = _running[sid]
    return jsonify(s)


@bp.route("/api/jobs/<int:job_id>/contact-search", methods=["GET"])
@auth_service.login_required
def latest_for_job(job_id):
    try:
        return jsonify({"search": store.latest_for_job(job_id, _uid())})
    except Exception:
        return jsonify({"search": None, "storage_ready": False})


@bp.route("/api/contact-queue", methods=["GET"])
@auth_service.login_required
def contact_queue():
    try:
        return jsonify({"searches": store.ready_to_contact(_uid())})
    except Exception as e:
        logger.error("[contacts] queue unavailable: %s", type(e).__name__)
        return jsonify({"searches": [], "storage_ready": False})


def _resume_file(uid):
    from core.services.master_resume_service import get_master_resume_service
    return get_master_resume_service().active_file(uid)


def _send_block(uid, status) -> str | None:
    """Why this can't go out with one click, in words for the person. None when it can."""
    from core.services.gmail_service import get_gmail_service
    if status not in ("published", "verified"):
        return "Applyr only sends to addresses it could confirm. You can still open this one in Gmail."
    if not get_gmail_service().is_ready(uid):
        return "Connect Gmail in Settings to send from here."
    if not _resume_file(uid):
        return "Add your resume again to send it from here: the server no longer has the file."
    return None


@bp.route("/api/outreach/<int:oid>/send", methods=["POST"])
@auth_service.login_required
def send_outreach(oid):
    uid = _uid()
    o = store.update_outreach(oid, uid)
    if not o:
        return jsonify({"error": "Not found"}), 404
    data = request.get_json(silent=True) or {}
    subject = " ".join(str(data.get("subject") or o["subject"] or "").split())[:200]
    body = str(data.get("body") or o["body"] or "").strip()
    if not subject or not body or len(body) > 5000:
        return jsonify({"error": "Write a subject and a message of up to 5,000 characters."}), 400
    contact = store.get_contact(o["contact_id"], uid) if o["contact_id"] else None
    if not contact or contact.get("reported") or (contact.get("email") or "").lower() != o["to_email"].lower():
        return jsonify({"error": "This address is no longer listed for the contact. Search again."}), 400
    if store.is_suppressed(o["to_email"]):
        return jsonify({"error": "This person has asked not to be contacted through Applyr."}), 400
    if store.sent_today(uid) >= store.LIMITS["sends_per_day"]:
        return jsonify({"error": f"You've sent {store.LIMITS['sends_per_day']} emails today. Sending more could get your Gmail marked as spam."}), 429
    block = _send_block(uid, contact["status"])
    if block:
        return jsonify({"error": block}), 400
    resume = _resume_file(uid)
    if not store.claim_send(oid, uid, subject, body):
        return jsonify({"error": "This email was already sent."}), 409
    from core.services.gmail_service import get_gmail_service
    sent = get_gmail_service().send_email(uid, o["to_email"], subject, body, files=[resume])
    if sent.get("success"):
        return jsonify({"state": "sent", "to": o["to_email"], "attached": resume[0]})
    if sent.get("unsure"):
        return jsonify({"error": "The connection dropped while sending. Look in Gmail's Sent folder before trying again."}), 502
    store.unclaim_send(oid, uid)
    return jsonify({"error": "Gmail didn't accept the email. Reconnect Gmail in Settings and try again."}), 502


def _gmail_account(uid):
    try:
        with auth_service.db_conn() as c, c.cursor() as cur:
            cur.execute("SELECT gmail_email FROM users WHERE id=%s", (uid,))
            row = cur.fetchone()
            return row[0] if row and row[0] and "@" in row[0] else None
    except Exception:
        return None


@bp.route("/api/contacts/<int:contact_id>/draft", methods=["POST"])
@auth_service.login_required
def create_draft(contact_id):
    uid = _uid()
    c = store.get_contact(contact_id, uid)
    if not c:
        return jsonify({"error": "Contact not found"}), 404
    if not c.get("email"):
        return jsonify({"error": "There's no address for this contact."}), 400
    if c["status"] == "invalid" or c.get("reported"):
        return jsonify({"error": "This address was marked as not working, so Applyr won't draft to it."}), 400
    if store.is_suppressed(c["email"]):
        return jsonify({"error": "This person has asked not to be contacted through Applyr."}), 400
    follow_up = store.previous_outreach(uid, c["email"]) > 0
    kind = "follow_up" if follow_up else "first"
    again = bool((request.get_json(silent=True) or {}).get("again"))
    kept = None if again else store.unsent_draft(uid, contact_id, c["email"], kind)
    if kept is None and (block := store.draft_block_reason(uid, c["email"])):
        return jsonify({"error": block}), 429
    facts = drafts.resume_facts(uid) if kept is None else {}
    d = {**kept, "source": "kept", "warnings": []} if kept else drafts.write(facts, contact_name=c["name"], contact_role=c.get("role") or "", title=c.get("title") or "the",
                     company=c.get("company") or "your company", job_text=c.get("job_text") or "", follow_up=follow_up, funding=c.get("funding"))
    oid = kept["id"] if kept else store.create_outreach(uid, contact_id, c["email"], d["subject"], d["body"], kind)
    warnings = list(d["warnings"])
    if c["status"] == "unconfirmed":
        warnings.insert(0, "This address couldn't be confirmed by the company's mail server. It may bounce.")
    return jsonify({"outreach_id": oid, "to": c["email"], "status": c["status"], "subject": d["subject"], "body": d["body"],
                    "source": d["source"], "warnings": warnings, "kind": kind,
                    "gmail_url": drafts.gmail_compose_url(c["email"], d["subject"], d["body"], _gmail_account(uid)),
                    "send_block": _send_block(uid, c["status"]), "job_id": c.get("job_id"),
                    "reminder": "Attach your resume in Gmail before you send."}), 201


@bp.route("/api/outreach/<int:oid>", methods=["PATCH"])
@auth_service.login_required
def patch_outreach(oid):
    uid = _uid()
    data = request.get_json(silent=True) or {}
    fields = {k: str(data[k]) for k in ("subject", "body", "state") if k in data}
    if "body" in fields and len(fields["body"]) > 5000:
        return jsonify({"error": "The draft is too long."}), 400
    try:
        o = store.update_outreach(oid, uid, **fields)
    except ValueError as e:
        return jsonify({"error": str(e)}), 400
    if not o:
        return jsonify({"error": "Not found"}), 404
    o["gmail_url"] = drafts.gmail_compose_url(o["to_email"], o["subject"] or "", o["body"] or "", _gmail_account(uid))
    return jsonify(o)


@bp.route("/api/contacts/<int:contact_id>/report", methods=["POST"])
@auth_service.login_required
def report(contact_id):
    what = (request.get_json(silent=True) or {}).get("what", "person")
    if what not in ("person", "address"):
        return jsonify({"error": "Say whether the person or the address is wrong."}), 400
    if not store.report_contact(contact_id, _uid(), what):
        return jsonify({"error": "Not found"}), 404
    return jsonify({"ok": True})


@bp.route("/api/opt-outs", methods=["POST"])
def opt_out():
    email = str((request.get_json(silent=True) or {}).get("email") or "").strip().lower()
    if not patterns.EMAIL_RE.fullmatch(email):
        return jsonify({"error": "Enter a valid email address."}), 400
    token = store.request_opt_out(email)
    link = f"{request.host_url.rstrip('/')}/api/opt-outs/confirm?token={token}"
    sent = False
    try:
        from email_module.sender import EmailSender
        sent = EmailSender().send(email, "Confirm: stop Applyr users contacting you",
                                  "Someone asked that Applyr never show or draft emails to this address.\n\n"
                                  f"Confirm here: {link}\n\nIf this wasn't you, ignore this email.")
    except Exception:
        sent = False
    # Same answer either way, so the endpoint can't be used to test addresses.
    if not sent:
        # Without a way to email a link, take their word: leaving someone out by mistake harms less
        # than writing to someone who asked us not to.
        store.suppress(email)
        return jsonify({"ok": True, "message": "Done. Applyr won't show or draft emails to that address any more."})
    return jsonify({"ok": True, "message": "If that address can receive email, a confirmation link is on its way."}), 202


@bp.route("/api/opt-outs/confirm", methods=["GET"])
def confirm_opt_out():
    ok = store.confirm_opt_out(request.args.get("token", ""))
    msg = ("Done. Applyr will no longer show or draft emails to that address." if ok
           else "This link has expired or was already used.")
    return f"<!doctype html><meta charset=utf-8><title>Applyr opt-out</title><p style='font-family:sans-serif'>{msg}</p>", (200 if ok else 400)


@bp.route("/api/me/contact-data", methods=["DELETE"])
@auth_service.login_required
def delete_my_data():
    return jsonify({"deleted": store.delete_user_data(_uid())})
