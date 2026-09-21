-- 021: Phase 42 discover experience filters (additive, idempotent).
-- Adds nullable REAL exp_min_years / exp_max_years on jobs (NULL = not
-- specified; never 0). No rows modified semantically by this migration:
-- columns default NULL; backfill is a separate operator step reusing the
-- existing deterministic experience parser (no LLM, no fabrication).
-- No DELETE/DROP/UPDATE of existing data.

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_name = 'jobs') THEN
        IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name = 'jobs' AND column_name = 'exp_min_years') THEN
            ALTER TABLE jobs ADD COLUMN exp_min_years REAL DEFAULT NULL;
        END IF;
        IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name = 'jobs' AND column_name = 'exp_max_years') THEN
            ALTER TABLE jobs ADD COLUMN exp_max_years REAL DEFAULT NULL;
        END IF;
    END IF;
END $$;
