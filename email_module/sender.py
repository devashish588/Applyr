"""
Email sender — Dual provider: Resend (primary) + Gmail API (fallback).

The Gmail path delegates to core.services.gmail_service, which stores each
user's OAuth token encrypted in their own `users` row (Fernet, same scheme as
the BYOK LLM key) instead of a single shared disk file — so every call that
can reach a logged-in user should pass its user_id through.
"""

import base64
import logging
import os

logger = logging.getLogger(__name__)


class EmailSender:
    """Send emails via Resend API (primary) or a user's Gmail connection (fallback)."""

    def __init__(self):
        self.resend_key   = os.getenv("RESEND_API_KEY", "")
        self.from_email   = os.getenv("FROM_EMAIL", "")
        self.from_name    = os.getenv("FROM_NAME", "Applyr AI")

    # ── Provider readiness checks ────────────────────────────────────────────
    @property
    def resend_configured(self) -> bool:
        return bool(self.resend_key and self.from_email)

    def gmail_ready(self, user_id=None) -> bool:
        from core.services.gmail_service import get_gmail_service
        return get_gmail_service().is_ready(user_id)

    @property
    def configured(self) -> bool:
        return self.resend_configured

    def provider_status(self, user_id=None) -> dict:
        """Granular health check for the Settings page / dashboard."""
        from core.services.gmail_service import get_gmail_service
        resend_ready = self.resend_configured
        gmail_status = get_gmail_service().get_status(user_id)
        gmail_auth = gmail_status.get("status") == "connected"

        active_provider = None
        if resend_ready:
            active_provider = "resend"
        elif gmail_auth:
            active_provider = "gmail"

        return {
            "active_provider": active_provider,
            "can_send": bool(active_provider),
            "resend": {
                "configured": resend_ready,
                "from_email": self.from_email or None,
            },
            "gmail": {
                "credentials": gmail_status.get("has_credentials", False),
                "token": gmail_status.get("has_token", False),
                "authenticated": gmail_auth,
                "account": gmail_status.get("account"),
            },
        }

    # ── Sending ───────────────────────────────────────────────────────────────
    def send(self, to: str, subject: str, body: str, attachments: list[str] | None = None, user_id=None,
             files: list[tuple[str, bytes]] | None = None) -> bool:
        if not to:
            logger.error("[email] No recipient address — cannot send")
            return False

        if self.resend_configured:
            return self._send_resend(to, subject, body, attachments or [], files or [])
        if self.gmail_ready(user_id):
            from core.services.gmail_service import get_gmail_service
            result = get_gmail_service().send_email(user_id, to, subject, body, attachments or [], files=files or [])
            return bool(result.get("success"))

        status = self.provider_status(user_id)
        logger.error(
            f"[email] No provider ready for user_id={user_id}. Resend configured={status['resend']['configured']}, "
            f"Gmail={status['gmail']}. "
            "Set RESEND_API_KEY, or connect Gmail in Settings."
        )
        return False

    def _send_resend(self, to: str, subject: str, body: str, attachments: list[str], files=()) -> bool:
        try:
            import resend
            resend.api_key = self.resend_key

            params = {
                "from": f"{self.from_name} <{self.from_email}>",
                "to": [to],
                "subject": subject,
                "text": body,
            }

            if attachments or files:
                from resend import Attachment
                atts = [Attachment(filename=name, content=base64.b64encode(data).decode()) for name, data in files]
                for path in attachments:
                    if os.path.exists(path):
                        with open(path, "rb") as f:
                            atts.append(Attachment(
                                filename=os.path.basename(path),
                                content=base64.b64encode(f.read()).decode(),
                            ))
                if atts:
                    params["attachments"] = atts

            response = resend.Emails.send(params)
            logger.info(f"[email] Sent via Resend to {to}: {response.get('id', 'OK')}")
            return True
        except Exception as e:
            logger.error(f"[email] Resend send failed: {e}")
            return False

    def send_test(self, to: str | None = None, user_id=None) -> dict:
        """
        Send a test email to verify the provider is working. Returns the full
        provider_status() so failures are diagnosable from the response alone.
        """
        recipient = to or self.from_email or "test@example.com"
        status_before = self.provider_status(user_id)

        success = self.send(
            to=recipient,
            subject="Applyr — Test Email",
            body=(
                "This is a test email from Applyr AI Agent.\n\n"
                "If you are reading this, your email provider is configured correctly.\n\n"
                "— Applyr"
            ),
            user_id=user_id,
        )

        return {
            "success": success,
            "to": recipient,
            "provider": status_before["active_provider"],
            "status": status_before,
        }


class GmailSender(EmailSender):
    """Shim for backward compatibility with orchestrator imports."""
    pass