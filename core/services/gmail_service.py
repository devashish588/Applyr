"""
Gmail OAuth Service — Secure, per-user Gmail API integration
=============================================================

OAuth flow:
  1. GET /api/gmail/auth-url       → returns Google auth URL (state carries the user)
  2. User authorizes in browser    → Google redirects to callback
  3. GET /api/gmail/callback?code= → exchanges code for token, stores it
                                      encrypted on that user's row
  4. GET /api/gmail/status         → returns that user's connection state
                                      (never exposes tokens)

Token refresh happens automatically on send if the token is expired. Tokens
are stored per user in `users.encrypted_gmail_token` (Fernet-encrypted,
same scheme as the BYOK LLM key — see auth_service.encrypt_api_key), never on
disk and never exposed in logs/API. The OAuth *client* config
(the GMAIL_CREDENTIALS_PATH file, else the GOOGLE_CLIENT_ID and
GOOGLE_CLIENT_SECRET that sign-in uses) is shared app registration, not a
secret per user.
"""

import base64
import json
import logging
import os
import time
from datetime import datetime, timezone
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email import encoders
from pathlib import Path
from typing import Dict, Optional, Tuple

logger = logging.getLogger(__name__)

SEND_SCOPE = "https://www.googleapis.com/auth/gmail.send"
# Headers only (From/To/Subject/Date), never message bodies: lets the follow-up
# tracker see that an outreach email was sent and whether the person replied.
METADATA_SCOPE = "https://www.googleapis.com/auth/gmail.metadata"
READ_SCOPES = (METADATA_SCOPE, "https://www.googleapis.com/auth/gmail.readonly",
               "https://www.googleapis.com/auth/gmail.modify", "https://mail.google.com/")
SCOPES = [SEND_SCOPE, METADATA_SCOPE]
# Google may grant fewer scopes than asked (the user can untick header access) or
# return earlier grants too; accept that instead of failing, and store what was granted.
os.environ.setdefault("OAUTHLIB_RELAX_TOKEN_SCOPE", "1")
ROOT = Path(__file__).resolve().parents[2]

# State store for the OAuth handshake (in-memory — short-lived, single process).
# Keyed by Google's `state` param; carries which user initiated the connect,
# since Google's redirect back to our callback doesn't reliably preserve the
# Flask session for every deployment proxy configuration.
_oauth_sessions: Dict[str, Tuple[str, Optional[int], float]] = {}
_OAUTH_SESSION_TTL_SECONDS = 600


def _resolve_project_path(path: str) -> str:
    p = Path(path)
    return str(p if p.is_absolute() else ROOT / p)


def _prune_oauth_sessions() -> None:
    now = time.time()
    for state, (_, _, created_at) in list(_oauth_sessions.items()):
        if now - created_at > _OAUTH_SESSION_TTL_SECONDS:
            _oauth_sessions.pop(state, None)


class GmailService:
    """Handles Gmail OAuth, per-user token management, and email sending."""

    def __init__(self):
        self.credentials_path = _resolve_project_path(
            os.getenv("GMAIL_CREDENTIALS_PATH", "./email_module/credentials.json")
        )

    @property
    def has_credentials_file(self) -> bool:
        from core.services.auth_service import google_configured
        return os.path.exists(self.credentials_path) or google_configured()

    def _flow(self, redirect_uri: str):
        from google_auth_oauthlib.flow import Flow
        opts = dict(scopes=SCOPES, redirect_uri=redirect_uri, pkce="S256", autogenerate_code_verifier=False)
        if os.path.exists(self.credentials_path):
            return Flow.from_client_secrets_file(self.credentials_path, **opts)
        from core.services.auth_service import _client_config
        return Flow.from_client_config(_client_config(), **opts)

    # ------------------------------------------------------------------ #
    # DB-backed per-user token storage (encrypted)
    # ------------------------------------------------------------------ #

    def _db_conn(self):
        from core.services.application_service import _resolve_database_url
        import psycopg2
        return psycopg2.connect(_resolve_database_url())

    def _load_user_row(self, user_id: Optional[int]) -> Optional[dict]:
        from psycopg2.extras import RealDictCursor
        conn = self._db_conn()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    "SELECT encrypted_gmail_token, gmail_email, gmail_connected_at "
                    "FROM users WHERE id = %s",
                    (user_id,),
                )
                row = cur.fetchone()
                return dict(row) if row else None
        finally:
            conn.close()

    def _persist_token(self, user_id: Optional[int], creds, account_email: Optional[str] = None) -> None:
        from core.services.auth_service import encrypt_api_key
        conn = self._db_conn()
        try:
            info = json.loads(creds.to_json())
            granted = getattr(creds, "granted_scopes", None)
            if granted:  # refresh must never ask for a scope the user did not grant
                info["scopes"] = [g for g in granted if "gmail" in g or g == "https://mail.google.com/"] or info.get("scopes")
            encrypted = encrypt_api_key(json.dumps(info))
            with conn.cursor() as cur:
                if account_email:
                    cur.execute(
                        "UPDATE users SET encrypted_gmail_token = %s, gmail_email = %s, "
                        "gmail_connected_at = %s WHERE id = %s",
                        (encrypted, account_email, datetime.now(timezone.utc).isoformat(), user_id),
                    )
                else:
                    cur.execute(
                        "UPDATE users SET encrypted_gmail_token = %s WHERE id = %s",
                        (encrypted, user_id),
                    )
            conn.commit()
        finally:
            conn.close()

    def _clear_token(self, user_id: Optional[int]) -> None:
        conn = self._db_conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE users SET encrypted_gmail_token = NULL, gmail_email = NULL, "
                    "gmail_connected_at = NULL WHERE id = %s",
                    (user_id,),
                )
            conn.commit()
        finally:
            conn.close()

    def _load_token(self, user_id: Optional[int]):
        """Load this user's Gmail credentials, if connected."""
        try:
            from core.services.auth_service import decrypt_api_key
            from google.oauth2.credentials import Credentials
            row = self._load_user_row(user_id)
            if not row or not row.get("encrypted_gmail_token"):
                return None
            raw = decrypt_api_key(row["encrypted_gmail_token"])
            if not raw:
                return None
            info = json.loads(raw)
            # Use the scopes this token was granted (older tokens: send only);
            # asking for more on refresh would make Google refuse the refresh.
            return Credentials.from_authorized_user_info(info, info.get("scopes") or [SEND_SCOPE])
        except Exception as e:
            logger.error("[gmail] Failed to load token for user %s: %s", user_id, e)
            return None

    # ------------------------------------------------------------------ #
    # Status / Validation
    # ------------------------------------------------------------------ #

    def get_status(self, user_id: Optional[int] = None) -> dict:
        """Return this user's connection status — never exposes tokens."""
        status = "not_configured"
        account = None
        token_valid = False
        token_expired = False
        expires_at = None

        if not self.has_credentials_file:
            status = "missing_credentials"
        else:
            row = self._load_user_row(user_id)
            if not row or not row.get("encrypted_gmail_token"):
                status = "not_authenticated"
            else:
                account = row.get("gmail_email")
                creds = self._load_token(user_id)
                if creds is None:
                    status = "invalid_token"
                else:
                    token_valid = creds.valid
                    if getattr(creds, "expiry", None):
                        expires_at = creds.expiry.isoformat()
                        expiry_utc = creds.expiry if creds.expiry.tzinfo else creds.expiry.replace(tzinfo=timezone.utc)
                        token_expired = expiry_utc < datetime.now(timezone.utc)

                    if token_valid and not token_expired:
                        status = "connected"
                    elif token_expired:
                        if self._refresh_token(user_id):
                            status = "connected"
                            token_expired = False
                        else:
                            status = "expired_token"
                    else:
                        status = "unauthorized"

        can_read = False
        if status == "connected":
            creds = self._load_token(user_id)
            can_read = bool(creds and any(sc in (creds.scopes or []) for sc in READ_SCOPES))
        return {
            "status": status,
            "configured": status == "connected",
            "can_read_replies": can_read,
            "account": account,
            "has_credentials": self.has_credentials_file,
            "has_token": bool(account) or status in ("connected", "expired_token", "unauthorized", "invalid_token"),
            "token_valid": token_valid,
            "token_expired": token_expired,
            "expires_at": expires_at,
        }

    def is_ready(self, user_id: Optional[int] = None) -> bool:
        """Check if this user's Gmail is fully ready to send."""
        return self.get_status(user_id).get("status") == "connected"

    # ------------------------------------------------------------------ #
    # OAuth Flow
    # ------------------------------------------------------------------ #

    def get_auth_url(self, redirect_uri: str, user_id: Optional[int] = None) -> Tuple[Optional[str], Optional[str]]:
        """Generate Google OAuth URL with explicit PKCE. Returns (url, error)."""
        try:
            flow = self._flow(redirect_uri)
            auth_url, state = flow.authorization_url(
                access_type="offline",
                include_granted_scopes="true",
                prompt="consent",
            )
            code_verifier = getattr(flow.oauth2session, "_code_verifier", None)
            if not code_verifier:
                return None, "Failed to generate OAuth PKCE verifier"
            _prune_oauth_sessions()
            _oauth_sessions[state] = (code_verifier, user_id, time.time())
            logger.info("[gmail] OAuth URL generated for user_id=%s (PKCE enabled)", user_id)
            return auth_url, None
        except Exception as e:
            logger.error("[gmail] Failed to generate auth URL: %s", e)
            return None, str(e)

    def handle_callback(self, code: str, state: str, redirect_uri: str) -> Tuple[bool, str]:
        """Handle OAuth callback — exchange code for token, store it encrypted
        on the user who started this flow (identified via the state map, not
        the current session — the browser round-trip to Google may not carry
        the session cookie back reliably in every deployment)."""
        try:
            _prune_oauth_sessions()
            session_entry = _oauth_sessions.pop(state, None)
            if not session_entry:
                logger.warning("[gmail] State mismatch or expired session in OAuth callback")
                return False, "OAuth session expired. Please try connecting Gmail again."

            code_verifier, user_id, _ = session_entry

            flow = self._flow(redirect_uri)
            flow.oauth2session._code_verifier = code_verifier
            flow.fetch_token(code=code)

            creds = flow.credentials

            account = "Unknown"
            if getattr(creds, "id_token", None):
                try:
                    payload = json.loads(
                        base64.urlsafe_b64decode(creds.id_token.split(".")[1] + "==")
                    )
                    account = payload.get("email", "Unknown")
                except Exception:
                    pass

            if account == "Unknown":  # Google names the account only when sign-in was part of the grant
                try:
                    import googleapiclient.discovery
                    gmail = googleapiclient.discovery.build("gmail", "v1", credentials=creds)
                    account = gmail.users().getProfile(userId="me").execute().get("emailAddress") or account
                except Exception as e:  # the person unticked header access
                    logger.info("[gmail] account address not available: %s", type(e).__name__)

            self._persist_token(user_id, creds, account_email=account)

            logger.info("[gmail] OAuth callback successful for user_id=%s — account: %s", user_id, account)
            return True, f"Gmail connected as {account}"
        except Exception as e:
            logger.error("[gmail] OAuth callback failed: %s", e)
            return False, str(e)

    # ------------------------------------------------------------------ #
    # Token Management
    # ------------------------------------------------------------------ #

    def _refresh_token(self, user_id: Optional[int]) -> bool:
        """Auto-refresh an expired token and persist the refreshed one. Returns True if valid."""
        try:
            from google.auth.transport.requests import Request
            creds = self._load_token(user_id)
            if not creds:
                return False
            if creds.expired and creds.refresh_token:
                creds.refresh(Request())
                self._persist_token(user_id, creds)
                logger.info("[gmail] Token refreshed for user_id=%s", user_id)
                return True
            return bool(creds.valid)
        except Exception as e:
            logger.error("[gmail] Token refresh failed for user_id=%s: %s", user_id, e)
            return False

    def revoke_token(self, user_id: Optional[int] = None) -> bool:
        """Revoke this user's Gmail access and clear their stored token."""
        try:
            from google.auth.transport.requests import Request
            creds = self._load_token(user_id)
            if creds:
                creds.revoke(Request())
            self._clear_token(user_id)
            logger.info("[gmail] Token revoked for user_id=%s", user_id)
            return True
        except Exception as e:
            logger.warning("[gmail] Token revoke failed for user_id=%s: %s", user_id, e)
            self._clear_token(user_id)
            return False

    # ------------------------------------------------------------------ #
    # Gmail API Service
    # ------------------------------------------------------------------ #

    def _ensure_service(self, user_id: Optional[int]):
        """Build a Gmail API client for this user, refreshing its token if needed."""
        try:
            from google.auth.transport.requests import Request
            import googleapiclient.discovery

            creds = self._load_token(user_id)
            if not creds:
                return None

            if not creds.valid:
                if creds.expired and creds.refresh_token:
                    creds.refresh(Request())
                    self._persist_token(user_id, creds)
                else:
                    return None

            return googleapiclient.discovery.build("gmail", "v1", credentials=creds)
        except Exception as e:
            logger.error("[gmail] Failed to build Gmail service for user_id=%s: %s", user_id, e)
            return None

    # ------------------------------------------------------------------ #
    # Sending
    # ------------------------------------------------------------------ #

    def send_email(
        self,
        user_id: Optional[int],
        to: str,
        subject: str,
        body: str,
        attachments: Optional[list] = None,
        from_email: Optional[str] = None,
        files: Optional[list] = None,
    ) -> dict:
        """Send email via this user's Gmail connection. Returns result dict; "unsure" is
        True when the connection dropped and the email may have gone out anyway.

        attachments are paths on disk, files are (name, bytes)."""
        try:
            service = self._ensure_service(user_id)
            if not service:
                return {"success": False, "error": "Gmail not connected or token expired — connect Gmail in Settings"}

            message = MIMEMultipart()
            message["to"] = to
            message["subject"] = subject
            if from_email:
                message["from"] = from_email
            message.attach(MIMEText(body, "plain"))

            for path in (attachments or []):
                if path and os.path.exists(path):
                    with open(path, "rb") as f:
                        part = MIMEBase("application", "octet-stream")
                        part.set_payload(f.read())
                    encoders.encode_base64(part)
                    part.add_header(
                        "Content-Disposition",
                        f'attachment; filename="{os.path.basename(path)}"',
                    )
                    message.attach(part)

            for name, data in files or []:
                part = MIMEBase("application", "octet-stream")
                part.set_payload(data)
                encoders.encode_base64(part)
                part.add_header("Content-Disposition", "attachment", filename=name)
                message.attach(part)

            raw = base64.urlsafe_b64encode(message.as_bytes()).decode()
            result = service.users().messages().send(userId="me", body={"raw": raw}).execute()

            msg_id = result.get("id", "unknown")
            logger.info("[gmail] Sent to %s for user_id=%s: %s", to, user_id, msg_id)
            return {"success": True, "message_id": msg_id, "to": to}
        except Exception as e:
            logger.error("[gmail] Send failed for user_id=%s: %s", user_id, e)
            return {"success": False, "error": str(e), "unsure": isinstance(e, (TimeoutError, ConnectionError))}

    def list_headers(self, user_id: Optional[int], label: str, since, limit: int = 400) -> list:
        """Headers (no bodies) of messages with this label, newest first, back to `since`.

        Gmail's search box can't be used with the headers-only permission, so
        this pages through the label and stops at the first page that reaches
        past `since`. Returns messages.get(format='metadata') dicts."""
        service = self._ensure_service(user_id)
        if not service:
            raise RuntimeError("Gmail not connected or token expired — connect Gmail in Settings")
        since_ms = int(since.timestamp() * 1000)
        out, token = [], None
        while len(out) < limit:
            page = service.users().messages().list(userId="me", labelIds=[label], maxResults=100,
                                                    pageToken=token).execute()
            ids = [m["id"] for m in page.get("messages", [])]
            if not ids:
                break
            got = []

            def _keep(_rid, resp, err):
                if err is None and resp:
                    got.append(resp)

            batch = service.new_batch_http_request(callback=_keep)
            for mid in ids:
                batch.add(service.users().messages().get(
                    userId="me", id=mid, format="metadata",
                    metadataHeaders=["From", "To", "Cc", "Subject", "Date", "X-Failed-Recipients"]))
            batch.execute()
            out += [m for m in got if int(m.get("internalDate", 0)) >= since_ms]
            if any(int(m.get("internalDate", 0)) < since_ms for m in got):
                break
            token = page.get("nextPageToken")
            if not token:
                break
        return out[:limit]

    def send_test(self, user_id: Optional[int] = None, to: Optional[str] = None) -> dict:
        """Send a test email to verify this user's Gmail connection is working."""
        row = self._load_user_row(user_id) or {}
        recipient = to or row.get("gmail_email") or os.getenv("FROM_EMAIL") or "test@example.com"
        result = self.send_email(
            user_id,
            to=recipient,
            subject="Applyr — Gmail Test",
            body=(
                "This is a test email from Applyr AI Agent.\n\n"
                "Your Gmail integration is working correctly.\n\n"
                f"Sent at: {datetime.now().isoformat()}\n"
                "— Applyr"
            ),
        )
        return {
            **result,
            "to": recipient,
            "provider": "gmail",
            "timestamp": datetime.now().isoformat(),
        }

    def get_account_email(self, user_id: Optional[int] = None) -> Optional[str]:
        """Get this user's connected Gmail account email address."""
        row = self._load_user_row(user_id)
        return (row or {}).get("gmail_email") or os.getenv("FROM_EMAIL")


# ------------------------------------------------------------------ #
# Singleton (stateless re: user — safe to share; every method takes user_id)
# ------------------------------------------------------------------ #

_gmail_instance: Optional[GmailService] = None


def get_gmail_service() -> GmailService:
    global _gmail_instance
    if _gmail_instance is None:
        _gmail_instance = GmailService()
    return _gmail_instance
