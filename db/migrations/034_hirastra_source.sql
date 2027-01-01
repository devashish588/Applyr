-- 034: read Hirastra's job lists (core/services/hirastra_feed.py). Additive and idempotent;
-- a row the owner has since switched off or deleted is not switched back on by a re-run
-- through scripts/migrate.py, which runs each file once.
INSERT INTO job_sources (id, name, url, host, enabled, source_type, adapter, created_at, updated_at,
                         source_role, primary_mode, direct_fetch_allowed, search_discovery_allowed)
SELECT 'hirastra-com', 'Hirastra — India fresher jobs', 'https://hirastra.com/jobs', 'hirastra.com', TRUE,
       'hirastra', 'HirastraAdapter', NOW()::text, NOW()::text, 'FEED', 'HIRASTRA', TRUE, FALSE
WHERE NOT EXISTS (SELECT 1 FROM job_sources WHERE host = 'hirastra.com');
