-- 018: Phase 27 YC graduation to Scrapling HTTP (bounded slices, SEARCH fallback)
-- Touches exactly one row: builtin-ycombinator-com. All other sources,
-- test/custom rows, and prior migrations untouched. Deterministic and
-- idempotent (guard matches only legacy SEARCH-configured rows; re-runs are
-- no-ops that succeed without error).

UPDATE job_sources
SET url='https://www.ycombinator.com/jobs/role/software-engineer',
    source_type='scrapling',
    adapter='ScraplingHTTPAdapter',
    source_role='JOB_BOARD',
    primary_mode='SCRAPLING_HTTP',
    direct_fetch_allowed=true,
    search_discovery_allowed=true
WHERE host='ycombinator.com'
  AND id='builtin-ycombinator-com'
  AND primary_mode='SEARCH';
