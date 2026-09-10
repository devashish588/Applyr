-- 015: Pipeline progress persistence (additive, idempotent)
-- Stores event pct for correct rehydration and prevents NaN on refresh.
-- Additive, idempotent, PostgreSQL/Neon safe.
-- No backfill required; existing rows remain readable with pct NULL.

DO $$
BEGIN
    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_name='pipeline_events') THEN
        IF NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='pipeline_events' AND column_name='pct') THEN
            ALTER TABLE pipeline_events ADD COLUMN pct INTEGER;
        END IF;
    END IF;
END $$;
