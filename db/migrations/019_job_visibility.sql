-- 019: Phase 40 job hide/dismiss visibility state (additive, idempotent).
-- Adds nullable jobs.hidden_at (TEXT ISO timestamp, NULL = visible).
-- No rows are modified by this migration: every existing job stays visible
-- (hidden_at NULL by default). No DELETE/DROP/UPDATE of existing data.
-- Consumers filter active surfaces with `hidden_at IS NULL`; history/detail
-- paths fetch by id and are unaffected.

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_name = 'jobs') THEN
        IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name = 'jobs' AND column_name = 'hidden_at') THEN
            ALTER TABLE jobs ADD COLUMN hidden_at TEXT DEFAULT NULL;
        END IF;
    END IF;
END $$;
