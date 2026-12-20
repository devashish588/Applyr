-- Per-user Gmail OAuth (additive, idempotent).
-- Replaces the single, file-based Gmail token (./email_module/token.json)
-- with an encrypted-at-rest token per user, same Fernet scheme already used
-- for BYOK LLM keys (key derived from SECRET_KEY).

ALTER TABLE users ADD COLUMN IF NOT EXISTS encrypted_gmail_token TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS gmail_email TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS gmail_connected_at TEXT;
