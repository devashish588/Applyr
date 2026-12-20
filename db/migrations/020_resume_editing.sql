-- 020: Phase 41 resume structured editing support (additive, idempotent).
-- Adds resumes.version (optimistic concurrency, backfilled to 1) and
-- resumes.updated_at (last manual-edit timestamp, NULL until first edit).
-- No rows are modified semantically: existing resumes keep version=1 and
-- NULL updated_at; parsed content untouched. No DELETE/DROP/UPDATE of data.

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_name = 'resumes') THEN
        IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name = 'resumes' AND column_name = 'version') THEN
            ALTER TABLE resumes ADD COLUMN version INTEGER DEFAULT 1;
        END IF;
        IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name = 'resumes' AND column_name = 'updated_at') THEN
            ALTER TABLE resumes ADD COLUMN updated_at TEXT DEFAULT NULL;
        END IF;
    END IF;
END $$;
