"""Which account the scheduled runs work for.

They use that account's resume, preferences and AI keys, so it takes two: the
account asks, and the owner (the oldest account) chooses. Either can undo it.
Without a choice they follow the oldest account with a resume (keys.owner_user_id).
"""
from __future__ import annotations

import logging

from flask import Blueprint, jsonify, request
from psycopg2 import errors

from core.ai import keys as ai_keys
from core.services import auth_service
from core.services.auth_service import db_conn

logger = logging.getLogger(__name__)
bp = Blueprint("scheduled_account", __name__)


def view(uid: int) -> dict:
    """What one account may know about it. Others' addresses are only for the owner."""
    follows, owner = ai_keys.owner_user_id(), auth_service.is_owner(uid)
    with db_conn(autocommit=True) as c, c.cursor() as cur:
        cur.execute("SELECT COUNT(*) FROM users")
        several = cur.fetchone()[0] > 1
        cur.execute("SELECT s.user_id, u.email, s.chosen_at IS NOT NULL, EXISTS (SELECT 1 FROM resumes r WHERE r.user_id = u.id AND r.active) "
                    "FROM scheduled_account s JOIN users u ON u.id = s.user_id ORDER BY s.asked_at")
        rows = cur.fetchall()
        cur.execute("SELECT email FROM users WHERE id = %s", (follows,))
        email = (cur.fetchone() or [None])[0]
    return {
        "several": several, "mine": follows == uid, "owner": owner,
        "account": email if owner or follows == uid else None,
        "asked": any(i == uid and not chosen for i, _, chosen, _ in rows),
        "chosen": any(chosen for _, _, chosen, _ in rows) if owner else any(i == uid and chosen for i, _, chosen, _ in rows),
        "requests": [{"id": i, "email": e, "has_resume": r} for i, e, chosen, r in rows if not chosen] if owner else [],
    }


def ask(uid: int) -> None:
    with db_conn(autocommit=True) as c, c.cursor() as cur:
        cur.execute("INSERT INTO scheduled_account (user_id) VALUES (%s) ON CONFLICT DO NOTHING", (uid,))


def withdraw(uid: int) -> None:
    with db_conn(autocommit=True) as c, c.cursor() as cur:
        cur.execute("DELETE FROM scheduled_account WHERE user_id = %s", (uid,))


def choose(uid: int | None) -> bool:
    """Follow an account that asked, or with None go back to the usual rule. False when it never asked."""
    with db_conn() as c, c.cursor() as cur:
        cur.execute("LOCK TABLE scheduled_account IN SHARE ROW EXCLUSIVE MODE")
        if uid is None:  # the one in use had its turn; it can ask again
            cur.execute("DELETE FROM scheduled_account WHERE chosen_at IS NOT NULL")
        else:
            cur.execute("SELECT 1 FROM scheduled_account WHERE user_id = %s", (uid,))
            if not cur.fetchone():
                c.rollback()
                return False
            cur.execute("UPDATE scheduled_account SET chosen_at = NULL WHERE chosen_at IS NOT NULL AND user_id <> %s", (uid,))
            cur.execute("UPDATE scheduled_account SET chosen_at = NOW() WHERE user_id = %s", (uid,))
        c.commit()
        return True


@bp.route("/api/scheduled-account", methods=["GET", "POST"])
@auth_service.login_required
def scheduled_account():
    uid = auth_service.current_user_id()
    try:
        if request.method == "POST":
            data = request.get_json(silent=True) or {}
            action = data.get("action")
            if action == "ask":
                ask(uid)
                if auth_service.is_owner(uid):
                    choose(uid)  # nobody else to wait for
            elif action == "withdraw":
                withdraw(uid)
            elif action in ("choose", "reset"):
                if not auth_service.is_owner(uid):
                    return jsonify({"error": "Only the owner of this Applyr can choose the account."}), 403
                target = data.get("user_id") if action == "choose" else None
                if action == "choose" and not (isinstance(target, int) and choose(target)):
                    return jsonify({"error": "That account hasn't asked, or no longer wants to be used."}), 400
                if action == "reset":
                    choose(None)
            else:
                return jsonify({"error": "Unknown action"}), 400
            from core.services.fit_rules import clear_context
            clear_context()
            ai_keys.clear_cache()
        return jsonify(view(uid))
    except errors.UndefinedTable:
        return jsonify({"error": "The server's database needs an update first."}), 503
    except Exception as e:
        logger.error("[scheduled_account] %s", type(e).__name__)
        return jsonify({"error": "Could not load which account scheduled runs use."}), 500
