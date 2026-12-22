"""HTTP API for the contact finder (PRD "Data model and API").

POST   /api/contact-searches              start a search (saved job, link or pasted text) -> 202 {id}
GET    /api/contact-searches/<id>         progress and, when done, the result (the client polls)
GET    /api/jobs/<job_id>/contact-search  the latest finished search for a saved job
POST   /api/contacts/<id>/draft           write a draft for a contact with a usable address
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
from core.services.contacts import drafts, finder, job_reader, patterns, store

logger = logging.getLogger(__name__)
bp = Blueprint("contacts", __name__)
_running: dict[str, str] = {}  # search id -> latest progress, for searches still in this process


def _uid():
    return auth_service.current_user_id()


def _run_search(sid: str, user_id, info: job_reader.JobInfo):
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
        result = finder.run(info, progress=progress, suppressed=store.suppressed_checker())
        store.finish_search(sid, user_id, result)
    except Exception as e:
        logger.exception("[contacts] search %s failed", sid)
        store.fail_search(sid, f"The search failed ({type(e).__name__}). Try again.")
    finally:
        _running.pop(sid, None)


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
    if str(data.get("domain") or "").strip():
        d = re.sub(r"^https?://", "", str(data["domain"]).strip().lower()).split("/")[0].removeprefix("www.")
        if not re.fullmatch(r"[a-z0-9-]+(\.[a-z0-9-]+)+", d) or not job_reader.is_company_host(d):
            return jsonify({"error": "That doesn't look like the company's own domain."}), 400
        info.domain, info.domain_source = job_reader.registrable(d), "you"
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


def _gmail_account(uid):
    try:
        with auth_service.db_conn() as c, c.cursor() as cur:
            cur.execute("SELECT gmail_email FROM users WHERE id=%s", (uid,))
            row = cur.fetchone()
            return row[0] if row and row[0] else None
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
    block = store.draft_block_reason(uid, c["email"])
    if block:
        return jsonify({"error": block}), 429
    follow_up = store.previous_outreach(uid, c["email"]) > 0
    facts = drafts.resume_facts(uid)
    d = drafts.write(facts, contact_name=c["name"], contact_role=c.get("role") or "", title=c.get("title") or "the",
                     company=c.get("company") or "your company", job_text=c.get("job_text") or "", follow_up=follow_up)
    oid = store.create_outreach(uid, contact_id, c["email"], d["subject"], d["body"], "follow_up" if follow_up else "first")
    warnings = list(d["warnings"])
    if c["status"] == "unconfirmed":
        warnings.insert(0, "This address couldn't be confirmed by the company's mail server. It may bounce.")
    return jsonify({"outreach_id": oid, "to": c["email"], "status": c["status"], "subject": d["subject"], "body": d["body"],
                    "source": d["source"], "warnings": warnings, "kind": "follow_up" if follow_up else "first",
                    "gmail_url": drafts.gmail_compose_url(c["email"], d["subject"], d["body"], _gmail_account(uid)),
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
        logger.warning("[contacts] opt-out confirmation could not be emailed (no Resend key configured)")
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
