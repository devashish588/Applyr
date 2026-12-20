-- 017: Phase 21 BuiltIn graduation to Scrapling HTTP primary (SEARCH fallback kept).
-- Touches exactly one row: the builtin builtin.com source. All other sources,
-- test/custom rows, and prior migrations are untouched. Deterministic and
-- idempotent (guard matches only legacy SEARCH-configured rows; re-runs are
-- no-ops that succeed without error).

UPDATE job_sources
SET url='https://builtin.com/jobs',
    source_type='scrapling',
    adapter='ScraplingHTTPAdapter',
    source_role='JOB_BOARD',
    primary_mode='SCRAPLING_HTTP',
    direct_fetch_allowed=true,
    search_discovery_allowed=true
WHERE host='builtin.com'
  AND id='builtin-builtin-com'
  AND primary_mode='SEARCH';
