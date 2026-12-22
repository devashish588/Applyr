-- 027: contact finder (PRD "Applyr contact finder PRD").
-- Additive and idempotent. Contacts are private to the user who searched;
-- nothing here is shared between users. Contact data expires after 90 days.

CREATE TABLE IF NOT EXISTS contact_searches (
    id            TEXT PRIMARY KEY,                       -- random id, returned to the client
    user_id       INTEGER REFERENCES users(id) ON DELETE CASCADE,
    job_id        INTEGER,                                -- jobs.id when searched from a saved job
    source_url    TEXT,
    title         TEXT,
    company       TEXT,
    domain        TEXT,
    status        TEXT NOT NULL DEFAULT 'running',        -- running | done | failed
    progress      TEXT,
    result_json   TEXT,
    error         TEXT,
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at   TIMESTAMPTZ,
    expires_at    TIMESTAMPTZ NOT NULL DEFAULT NOW() + INTERVAL '90 days'
);
CREATE INDEX IF NOT EXISTS idx_contact_searches_user ON contact_searches (user_id, created_at DESC);

CREATE TABLE IF NOT EXISTS contacts (
    id           SERIAL PRIMARY KEY,
    user_id      INTEGER REFERENCES users(id) ON DELETE CASCADE,
    search_id    TEXT REFERENCES contact_searches(id) ON DELETE CASCADE,
    job_id       INTEGER,
    name         TEXT NOT NULL,
    role         TEXT,
    match_score  INTEGER NOT NULL DEFAULT 0,
    rank         INTEGER NOT NULL DEFAULT 0,                -- 0 = best match
    reported     BOOLEAN NOT NULL DEFAULT FALSE,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    expires_at   TIMESTAMPTZ NOT NULL DEFAULT NOW() + INTERVAL '90 days'
);
CREATE INDEX IF NOT EXISTS idx_contacts_user ON contacts (user_id);

CREATE TABLE IF NOT EXISTS contact_emails (
    id          SERIAL PRIMARY KEY,
    contact_id  INTEGER REFERENCES contacts(id) ON DELETE CASCADE,
    email       TEXT NOT NULL,
    status      TEXT NOT NULL CHECK (status IN ('published', 'verified', 'unconfirmed', 'invalid')),
    provider    TEXT,                                       -- how it was found / checked
    checked_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS contact_evidence (
    id          SERIAL PRIMARY KEY,
    contact_id  INTEGER REFERENCES contacts(id) ON DELETE CASCADE,
    source_url  TEXT,
    claim       TEXT,
    found_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS outreach (
    id          SERIAL PRIMARY KEY,
    user_id     INTEGER REFERENCES users(id) ON DELETE CASCADE,
    contact_id  INTEGER REFERENCES contacts(id) ON DELETE SET NULL,
    email_hash  TEXT NOT NULL,                              -- keyed hash: limits per recipient without storing it twice
    to_email    TEXT NOT NULL,
    subject     TEXT,
    body        TEXT,
    kind        TEXT NOT NULL DEFAULT 'first' CHECK (kind IN ('first', 'follow_up')),
    state       TEXT NOT NULL DEFAULT 'draft' CHECK (state IN ('draft', 'opened', 'sent', 'replied', 'bounced')),
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    sent_at     TIMESTAMPTZ
);
CREATE INDEX IF NOT EXISTS idx_outreach_user ON outreach (user_id, created_at DESC);
CREATE INDEX IF NOT EXISTS idx_outreach_hash ON outreach (email_hash, created_at DESC);

-- Opted-out addresses: only a keyed hash and the date are kept.
CREATE TABLE IF NOT EXISTS email_suppressions (
    email_hash  TEXT PRIMARY KEY,
    created_at  TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS opt_out_requests (
    token        TEXT PRIMARY KEY,
    email_hash   TEXT NOT NULL,
    created_at   TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    confirmed_at TIMESTAMPTZ
);
