-- 038: which account the scheduled runs work for, when an install has several.
-- Before this it was always the oldest account with a resume, and nothing said so:
-- someone with a second account changed its settings and no scheduled run noticed.
-- An account asks, the owner chooses. Without a choice the old rule stands.
CREATE TABLE IF NOT EXISTS scheduled_account (
    user_id   INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    asked_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    chosen_at TIMESTAMPTZ           -- NULL: asked, not chosen
);
-- At most one account is chosen.
CREATE UNIQUE INDEX IF NOT EXISTS uq_scheduled_account_chosen ON scheduled_account ((TRUE)) WHERE chosen_at IS NOT NULL;
