-- 036: Indian startups that just raised money, read from startup news
-- (core/services/funded_startups.py). Additive and idempotent. Shared by every
-- account, like jobs; the old startup_companies table is no longer used.
CREATE TABLE IF NOT EXISTS funding_rounds (
    id            SERIAL PRIMARY KEY,
    company       TEXT NOT NULL,
    company_key   TEXT NOT NULL,                 -- letters and digits only, to recognise the same company
    amount        TEXT,                          -- as the news states it; NULL when it gives none
    round         TEXT,
    investors     TEXT,
    city          TEXT,
    sector        TEXT,
    founders      JSONB NOT NULL DEFAULT '[]',   -- names the article gives
    announced_at  TIMESTAMPTZ NOT NULL,
    sources       JSONB NOT NULL DEFAULT '[]',   -- [{name, url}], the first one first
    created_at    TIMESTAMPTZ NOT NULL DEFAULT NOW()
);
CREATE INDEX IF NOT EXISTS idx_funding_rounds_announced ON funding_rounds (announced_at DESC);
CREATE INDEX IF NOT EXISTS idx_funding_rounds_key ON funding_rounds (company_key);
