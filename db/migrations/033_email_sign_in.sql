-- 033: sign in with an email and password, for installs without Google sign-in.
-- Additive and idempotent: Google accounts are unchanged.
ALTER TABLE users ALTER COLUMN google_sub DROP NOT NULL;
ALTER TABLE users ADD COLUMN IF NOT EXISTS password_hash TEXT;
CREATE UNIQUE INDEX IF NOT EXISTS uq_users_password_email ON users (LOWER(email)) WHERE password_hash IS NOT NULL;
