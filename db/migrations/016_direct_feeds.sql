-- 016: Phase 18 direct RSS/JSON acquisition for WeWorkRemotely, RemoteOK, Remotive.
-- Moves exactly these three built-in sources off SEARCH primary onto their official
-- public feeds/endpoints. Tavily/SEARCH remains only as truthful fallback on primary
-- failure (existing dispatch_with_policy behavior); it is no longer the primary path.
-- Scoped to legacy SEARCH-configured builtin rows only: operator-customized rows and
-- the other nine sources are untouched. Deterministic and idempotent (re-runs match
-- the already-migrated values, so subsequent executions are no-ops).

-- WeWorkRemotely -> official public RSS feed (single canonical feed, no category feeds)
UPDATE job_sources
SET url='https://weworkremotely.com/remote-jobs.rss',
    source_type='rss',
    adapter='RSSAdapter',
    source_role='AGGREGATOR',
    primary_mode='RSS',
    direct_fetch_allowed=true,
    search_discovery_allowed=true
WHERE host='weworkremotely.com'
  AND id LIKE 'builtin-%'
  AND (primary_mode='SEARCH' OR url='https://weworkremotely.com');

-- RemoteOK -> official public JSON API
UPDATE job_sources
SET url='https://remoteok.com/api',
    source_type='json',
    adapter='JSONAdapter',
    source_role='AGGREGATOR',
    primary_mode='JSON',
    direct_fetch_allowed=true,
    search_discovery_allowed=true
WHERE host='remoteok.com'
  AND id LIKE 'builtin-%'
  AND (primary_mode='SEARCH' OR url='https://remoteok.com');

-- Remotive -> official public JSON API (RSS mode was incorrect for this endpoint)
UPDATE job_sources
SET url='https://remotive.com/api/remote-jobs',
    source_type='json',
    adapter='JSONAdapter',
    source_role='FEED',
    primary_mode='JSON',
    direct_fetch_allowed=true,
    search_discovery_allowed=true
WHERE host='remotive.com'
  AND id LIKE 'builtin-%'
  AND (primary_mode IN ('SEARCH','RSS') OR url='https://remotive.com');
