"""
Auth Service — Applyr 2.0 multi-user accounts
================================================

Google OAuth or email-and-password login + per-user BYOK LLM API key storage,
encrypted at rest. A forgotten password: core/services/password_reset.py.

Built on `google-auth-oauthlib` / `google-auth`, already a dependency for
Gmail integration — no new heavy dependency added for login.

Session: Flask's signed session cookie (app.config["SECRET_KEY"]) holds only
`user_id`. No tokens, no PII, in the cookie itself.
"""

import base64
import hashlib
import logging
import os
import re
from contextlib import contextmanager
from functools import wraps
from typing import Optional

from psycopg2 import errors
from psycopg2.extras import RealDictCursor
from werkzeug.security import check_password_hash, generate_password_hash
from flask import jsonify, redirect, request, session, url_for
from google_auth_oauthlib.flow import Flow
from google.oauth2 import id_token as google_id_token
from google.auth.transport import requests as google_requests
from cryptography.fernet import Fernet, InvalidToken

logger = logging.getLogger(__name__)

GOOGLE_SCOPES = [
    "openid",
    "https://www.googleapis.com/auth/userinfo.email",
    "https://www.googleapis.com/auth/userinfo.profile",
]


def _client_config() -> dict:
    client_id = os.getenv("GOOGLE_CLIENT_ID")
    client_secret = os.getenv("GOOGLE_CLIENT_SECRET")
    if not client_id or not client_secret:
        raise EnvironmentError(
            "GOOGLE_CLIENT_ID / GOOGLE_CLIENT_SECRET not set in .env — "
            "create an OAuth 2.0 Client ID (Web application) in Google Cloud Console."
        )
    return {
        "web": {
            "client_id": client_id,
            "client_secret": client_secret,
            "auth_uri": "https://accounts.google.com/o/oauth2/auth",
            "token_uri": "https://oauth2.googleapis.com/token",
        }
    }


def _redirect_uri() -> str:
    # Overridable for deployments behind a proxy/different public host.
    configured = os.getenv("GOOGLE_OAUTH_REDIRECT_URI")
    if configured:
        return configured
    public = os.getenv("PUBLIC_URL", "").strip().rstrip("/")
    if public:  # behind Firebase Hosting the request host is the Cloud Run URL
        return public + "/api/auth/callback"
    return url_for("auth_callback", _external=True)


def build_auth_flow(state: Optional[str] = None) -> Flow:
    return Flow.from_client_config(
        _client_config(),
        scopes=GOOGLE_SCOPES,
        state=state,
        redirect_uri=_redirect_uri(),
        pkce="S256",
        autogenerate_code_verifier=False,
    )


def verify_id_token(token: str) -> dict:
    """Verify a Google ID token and return its claims (sub, email, name)."""
    client_id = os.getenv("GOOGLE_CLIENT_ID")
    claims = google_id_token.verify_oauth2_token(token, google_requests.Request(), client_id)
    return claims


# ── Session helpers ───────────────────────────────────────────────────────────
def current_user_id() -> Optional[int]:
    return session.get("user_id")


def login_required(view_func):
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if current_user_id() is None:
            return jsonify({"error": "Authentication required"}), 401
        return view_func(*args, **kwargs)
    return wrapped


def is_owner(user_id: Optional[int]) -> bool:
    """Whether this is the owner's account: the oldest one. A local install without
    sign-in has no accounts in use, so whoever is at the computer is the owner."""
    if user_id is None:
        return True
    try:
        with db_conn() as conn:
            with conn.cursor() as cur:
                cur.execute("SELECT MIN(id) FROM users")
                return cur.fetchone()[0] == user_id
    except Exception as e:
        logger.warning("[auth] could not check the owner, so refusing: %s", type(e).__name__)
        return False


def owner_required(view_func):
    """For changes that affect everyone. Signed-out visitors are already refused
    by the app's sign-in check wherever sign-in is required."""
    @wraps(view_func)
    def wrapped(*args, **kwargs):
        if not is_owner(current_user_id()):
            return jsonify({"success": False, "error": "Only the owner of this Applyr can change job sources"}), 403
        return view_func(*args, **kwargs)
    return wrapped


# ── Connection helper (pooled connection, matches master_resume_service._conn) ──
@contextmanager
def db_conn(autocommit: bool = False):
    from core.services.application_service import _resolve_database_url
    from db import pg_pool
    url = _resolve_database_url()
    if not url:
        raise RuntimeError("DATABASE_URL not set")
    conn = pg_pool.connect(url, autocommit=autocommit)
    try:
        yield conn
    finally:
        conn.close()


# ── Email and password ─────────────────────────────────────────────────────────
class SignInError(ValueError):
    """Its text is shown to the person."""


class EmailSignInNotReady(RuntimeError):
    """Migration 033 has not been run."""


EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")
MIN_PASSWORD, MAX_PASSWORD = 8, 200
# Checked when no account has the address, so both answers take as long.
_NO_ACCOUNT = generate_password_hash("no account has this password")


def google_configured() -> bool:
    return bool(os.getenv("GOOGLE_CLIENT_ID") and os.getenv("GOOGLE_CLIENT_SECRET"))


def _checked_password(password: str) -> str:
    if not MIN_PASSWORD <= len(password) <= MAX_PASSWORD:
        raise SignInError(f"Use a password of at least {MIN_PASSWORD} characters.")
    if len(set(password.lower().replace(" ", ""))) < 4:  # "aaaaaaaa", eight spaces
        raise SignInError("That password is too easy to guess. Use more different letters or numbers.")
    return password


def new_hash(password: str) -> str:
    """The hash to store for a new password, or SignInError with what is wrong with it."""
    return generate_password_hash(_checked_password(password))


def _accounts_changed() -> None:
    """Whether there is only one account is remembered for a minute: a new one must count at once."""
    from core.ai import keys
    keys.clear_cache()


def register(email: str, password: str, name: str = "") -> int:
    """Create an email account and return its id."""
    email = email.strip().lower()
    if len(email) > 254 or not EMAIL_RE.fullmatch(email):
        raise SignInError("Enter a valid email address.")
    _checked_password(password)
    try:
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT password_hash IS NULL FROM users WHERE LOWER(email) = %s LIMIT 1", (email,))
            row = cur.fetchone()
            if row:
                raise SignInError("This email signs in with Google. Use the Google button." if row[0]
                                  else "This email already has an account. Sign in instead.")
            cur.execute("INSERT INTO users (email, name, password_hash, last_login_at) VALUES (%s,%s,%s,NOW()) RETURNING id",
                        (email, name.strip()[:120] or None, generate_password_hash(password)))
            user_id = cur.fetchone()[0]
            conn.commit()
            _accounts_changed()
            return user_id
    except errors.UniqueViolation:
        raise SignInError("This email already has an account. Sign in instead.") from None
    except errors.UndefinedColumn as e:
        raise EmailSignInNotReady from e


def sign_in(email: str, password: str) -> int:
    """The id of the account with this email and password."""
    try:
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT id, password_hash FROM users WHERE LOWER(email) = %s AND password_hash IS NOT NULL",
                        (email.strip().lower(),))
            user_id, saved = cur.fetchone() or (None, _NO_ACCOUNT)
            if not check_password_hash(saved, password[:MAX_PASSWORD + 1]) or user_id is None:
                raise SignInError("That email and password don't match an account.")
            cur.execute("UPDATE users SET last_login_at = NOW() WHERE id = %s", (user_id,))
            conn.commit()
            return user_id
    except errors.UndefinedColumn as e:
        raise EmailSignInNotReady from e


def set_password(email: str, password: str) -> bool:
    """Replace an email account's password. False when no email account has that address."""
    hashed = generate_password_hash(_checked_password(password))
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute("UPDATE users SET password_hash = %s WHERE LOWER(email) = %s AND password_hash IS NOT NULL",
                    (hashed, email.strip().lower()))
        conn.commit()
        return cur.rowcount == 1


def has_password_account(email: str) -> bool:
    """Google sign-in must not open or copy an account whose address nobody has proved is theirs."""
    try:
        with db_conn() as conn, conn.cursor() as cur:
            cur.execute("SELECT 1 FROM users WHERE LOWER(email) = %s AND password_hash IS NOT NULL", (email.strip().lower(),))
            return cur.fetchone() is not None
    except errors.UndefinedColumn:
        return False


# ── User upsert ────────────────────────────────────────────────────────────────
def upsert_user(conn, google_sub: str, email: str, name: Optional[str]) -> int:
    """Insert or update a user row by google_sub; returns the user's id."""
    with conn.cursor() as cur:
        cur.execute(
            """
            INSERT INTO users (google_sub, email, name, last_login_at)
            VALUES (%s, %s, %s, NOW())
            ON CONFLICT (google_sub) DO UPDATE
                SET email = EXCLUDED.email,
                    name = EXCLUDED.name,
                    last_login_at = NOW()
            RETURNING id
            """,
            (google_sub, email, name),
        )
        row = cur.fetchone()
        _accounts_changed()
        return row[0] if not isinstance(row, dict) else row["id"]


# ── Data export / account deletion (privacy) ────────────────────────────────────
# Every per-user table from migration 022, keyed by user_id. Excludes
# `users` itself (returned separately, minus the encrypted API key) and
# `jobs`/`job_sources` (the shared discovery pool — not this user's data).
_USER_DATA_TABLES = (
    "resumes", "applications", "studio_runs", "interviews",
    "follow_ups", "feedback", "human_decisions",
    "user_profiles", "job_drafts",  # migration 031
    "studio_chat_messages", "contact_searches", "contacts", "outreach",
)


def export_user_data(user_id: int) -> dict:
    """Return everything this user owns, for a self-service data export.
    Never includes the encrypted_llm_api_key — a user can see that a key is
    set (via /api/user/api-key) but never its value or ciphertext."""
    with db_conn() as conn:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute(
                "SELECT id, email, name, llm_provider, created_at, last_login_at "
                "FROM users WHERE id = %s",
                (user_id,),
            )
            user_row = cur.fetchone()
            data = {"user": dict(user_row) if user_row else None}
            for table in _USER_DATA_TABLES:
                cur.execute("SELECT to_regclass(%s) AS t", (table,))
                if cur.fetchone()["t"] is None:  # its migration has not been run yet
                    data[table] = []
                    continue
                cur.execute(f"SELECT * FROM {table} WHERE user_id = %s", (user_id,))
                data[table] = [dict(r) for r in cur.fetchall()]
            return data


def export_file(user_id: int) -> bytes:
    """A zip of everything above as readable JSON, with the resume files as they were uploaded."""
    import io
    import json
    import zipfile
    data = export_user_data(user_id)
    with db_conn(autocommit=True) as conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
        cur.execute("SELECT title, company, location, url, jd_text, scraped_at FROM jobs j WHERE to_jsonb(j) ->> 'private_to' = %s", (str(user_id),))
        data["jobs_you_added"] = [dict(r) for r in cur.fetchall()]
        cur.execute("SELECT r.id, r.filename, f.data FROM resumes r JOIN resume_files f ON f.resume_id = r.id WHERE r.user_id = %s", (user_id,))
        files = [dict(r) for r in cur.fetchall()]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("applyr-data.json", json.dumps(data, indent=2, default=str, ensure_ascii=False))
        for f in files:
            name = re.sub(r"[^\w. -]", "_", os.path.basename(f["filename"] or "resume"))
            z.writestr(f"resumes/{f['id']}-{name}", bytes(f["data"]))
    return buf.getvalue()


def delete_user(user_id: int) -> None:
    """Permanently delete a user and everything they own (cascades via the
    ON DELETE CASCADE foreign keys added in migration 022), and the files on the server's disk."""
    try:
        from core.services.gmail_service import get_gmail_service
        get_gmail_service().revoke_token(user_id)  # Google forgets the permission too
    except Exception as e:
        logger.warning("[auth] Gmail permission not withdrawn: %s", type(e).__name__)
    with db_conn() as conn, conn.cursor() as cur:
        cur.execute("SELECT stored_path FROM resumes WHERE user_id = %s", (user_id,))
        paths = [r[0] for r in cur.fetchall()]
        cur.execute("SELECT tailored_resume_path, cover_letter_path FROM job_drafts WHERE user_id = %s", (user_id,))
        paths += [p for r in cur.fetchall() for p in r]
        conn.commit()
    with db_conn() as conn:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM users WHERE id = %s", (user_id,))
        conn.commit()
    _accounts_changed()
    forget_files(paths)


def forget_files(paths) -> None:
    """Delete a person's files, only ever inside the folders Applyr writes them to."""
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    homes = [root / "resume", root / "uploads", Path(os.getenv("UPLOAD_DIR", root / "uploads")).resolve()]
    try:
        from core.services.master_resume_service import _resume_dir
        homes.append(_resume_dir().resolve())
    except Exception:
        pass
    for p in {p for p in paths if p}:
        try:
            full = (root / p).resolve()
            if full.is_file() and any(full.is_relative_to(h) for h in homes):
                full.unlink()
        except (OSError, ValueError):
            logger.warning("[auth] a deleted person's file could not be removed")


# ── BYOK API key encryption (Fernet, key derived from SECRET_KEY) ──────────────
def _fernet() -> Fernet:
    secret = os.getenv("SECRET_KEY", "dev-secret-change-me")
    # Fernet needs a 32-byte urlsafe-base64 key; derive one deterministically
    # from SECRET_KEY so no separate key-management is required.
    digest = hashlib.sha256(secret.encode("utf-8")).digest()
    return Fernet(base64.urlsafe_b64encode(digest))


def encrypt_api_key(plaintext: str) -> str:
    return _fernet().encrypt(plaintext.encode("utf-8")).decode("utf-8")


def decrypt_api_key(ciphertext: str) -> Optional[str]:
    try:
        return _fernet().decrypt(ciphertext.encode("utf-8")).decode("utf-8")
    except (InvalidToken, ValueError):
        logger.error("[auth] Failed to decrypt stored API key — SECRET_KEY may have changed")
        return None


def mask_api_key(plaintext: str) -> str:
    if not plaintext or len(plaintext) < 8:
        return "****"
    return f"{plaintext[:4]}...{plaintext[-4:]}"
