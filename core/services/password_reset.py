"""A forgotten password, and who may set a new one.

Three ways, all ending at the same page:
- signing in with Google as that address (Google vouches for it), which needs no email;
- a link by email, when the server has its own mail key;
- otherwise the request waits for the owner, who makes the link and sends it to that address.

A new password signs every other device out.
"""
from __future__ import annotations

import hashlib
import os
import secrets
import time
from typing import Optional

from psycopg2.extras import RealDictCursor
from werkzeug.security import check_password_hash

from core.services import auth_service
from core.services.auth_service import SignInError, db_conn

LINK_HOURS = 24
_CHECK_EVERY = 60  # seconds a person's "signed out since" is remembered
_since: dict[int, tuple[float, float]] = {}


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _password_account(cur, email: str) -> Optional[int]:
    cur.execute("SELECT id FROM users WHERE LOWER(email) = %s AND password_hash IS NOT NULL", (email.strip().lower(),))
    row = cur.fetchone()
    return (row["id"] if isinstance(row, dict) else row[0]) if row else None


def google_vouches(claims: dict) -> bool:
    """Google runs the mailbox itself, so signing in proves the address. For others it only once sent a code there."""
    email = str(claims.get("email") or "").lower()
    return bool(claims.get("email_verified")) and (email.endswith(("@gmail.com", "@googlemail.com")) or bool(claims.get("hd")))


def account_for(email: str) -> Optional[int]:
    with db_conn(autocommit=True) as c, c.cursor() as cur:
        return _password_account(cur, email)


def ask(email: str) -> None:
    """Note that someone forgot the password of this address. Says nothing about whether it has an account."""
    with db_conn() as c, c.cursor() as cur:
        uid = _password_account(cur, email)
        if uid is not None:
            cur.execute("DELETE FROM password_resets WHERE user_id = %s AND token_hash IS NULL", (uid,))
            cur.execute("INSERT INTO password_resets (user_id) VALUES (%s)", (uid,))
        c.commit()


def waiting() -> list[dict]:
    """Requests the owner can answer, newest first."""
    with db_conn(autocommit=True) as c, c.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT r.user_id, u.email, r.asked_at FROM password_resets r JOIN users u ON u.id = r.user_id "
                    "WHERE r.token_hash IS NULL AND r.asked_at > NOW() - INTERVAL '7 days' ORDER BY r.asked_at DESC LIMIT 20")
        return [{**r, "asked_at": r["asked_at"].isoformat()} for r in cur.fetchall()]


def make_link(user_id: int, site: str) -> Optional[dict]:
    """{email, link} for a request that is waiting; None when there is none."""
    token = secrets.token_urlsafe(32)
    with db_conn() as c, c.cursor() as cur:
        cur.execute("UPDATE password_resets SET token_hash = %s, expires_at = NOW() + make_interval(hours => %s) "
                    "WHERE user_id = %s AND token_hash IS NULL RETURNING (SELECT email FROM users WHERE id = user_id)", (_hash(token), LINK_HOURS, user_id))
        row = cur.fetchone()
        c.commit()
    # After a # the secret stays in the browser: it is in no server's log.
    return {"email": row[0], "link": f"{site}/reset-password#{token}"} if row else None


def send_link(email: str, site: str) -> None:
    """Email the link, when the server can send mail itself."""
    from email_module.sender import EmailSender
    uid = account_for(email)
    made = make_link(uid, site) if uid is not None else None
    if made:
        EmailSender().send(made["email"], "Set a new Applyr password",
                           f"Someone asked for a new password for your Applyr account.\n\nSet it here within {LINK_HOURS} hours:\n{made['link']}\n\n"
                           "If this wasn't you, ignore this email. Your password stays the same.")


def can_email() -> bool:
    return bool(os.getenv("RESEND_API_KEY") and os.getenv("FROM_EMAIL"))


def use(password: str, token: str = "", vouched: Optional[int] = None) -> int:
    """Set the new password with a link's secret, or for the account Google vouched for. Returns the account."""
    hashed = auth_service.new_hash(password)
    with db_conn() as c, c.cursor() as cur:
        uid = vouched
        if token:
            cur.execute("UPDATE password_resets SET used_at = NOW() WHERE token_hash = %s AND used_at IS NULL AND expires_at > NOW() RETURNING user_id", (_hash(token),))
            row = cur.fetchone()
            uid = row[0] if row else None
        if uid is None:
            raise SignInError("This link has expired or was already used. Ask for a new one.")
        _set(cur, uid, hashed)
        c.commit()
    _since.pop(uid, None)
    return uid


def change(user_id: int, old: str, new: str) -> None:
    hashed = auth_service.new_hash(new)
    with db_conn() as c, c.cursor() as cur:
        cur.execute("SELECT password_hash FROM users WHERE id = %s", (user_id,))
        row = cur.fetchone()
        if not row or not row[0]:
            raise SignInError("This account signs in with Google, so it has no password here.")
        if not check_password_hash(row[0], old[:auth_service.MAX_PASSWORD + 1]):
            raise SignInError("That isn't your current password.")
        _set(cur, user_id, hashed)
        c.commit()
    _since.pop(user_id, None)


def _set(cur, user_id: int, hashed: str) -> None:
    cur.execute("UPDATE users SET password_hash = %s, sessions_from = NOW() WHERE id = %s", (hashed, user_id))
    cur.execute("DELETE FROM password_resets WHERE user_id = %s AND used_at IS NULL", (user_id,))  # other links die with the old password


def signed_out_since(user_id: int) -> float:
    """Sign-ins from before this moment no longer count (0: all do)."""
    now = time.monotonic()
    known = _since.get(user_id)
    if known and now - known[1] < _CHECK_EVERY:
        return known[0]
    with db_conn(autocommit=True) as c, c.cursor() as cur:
        cur.execute("SELECT to_jsonb(u) ->> 'sessions_from', EXTRACT(EPOCH FROM (to_jsonb(u) ->> 'sessions_from')::timestamptz) FROM users u WHERE id = %s", (user_id,))
        row = cur.fetchone()
    at = float(row[1]) if row and row[1] is not None else 0.0
    _since[user_id] = (at, now)
    return at
