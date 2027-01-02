-- 041: a forgotten password (core/services/password_reset.py). Additive.
-- Only a hash of a link's secret is kept, so nobody can use one from a copy of the database.
CREATE TABLE IF NOT EXISTS password_resets (
    id          SERIAL PRIMARY KEY,
    user_id     INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    asked_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    token_hash  TEXT UNIQUE,          -- NULL: asked, no link made yet
    expires_at  TIMESTAMPTZ,
    used_at     TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_password_resets_user ON password_resets (user_id);
-- Sign-ins older than this no longer count: set when the password changes.
ALTER TABLE users ADD COLUMN IF NOT EXISTS sessions_from TIMESTAMPTZ;
