-- 028: job trust (PRD phase 1): liveness and a real-job score (additive, idempotent).
--   last_checked_at  when the job's board was last re-fetched to see if it is still open
--   closed_at        when the job disappeared from its board (NULL = open or unknown)
--   real_score       0-100 real-job score from core/services/job_trust.py
--   real_reasons     JSON list of the reasons behind the score
-- Nullable, no defaults, no existing rows modified. Discover hides closed jobs
-- and jobs scored under the threshold unless "Show hidden jobs" is on.

ALTER TABLE jobs ADD COLUMN IF NOT EXISTS last_checked_at TEXT DEFAULT NULL;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS closed_at TEXT DEFAULT NULL;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS real_score INTEGER DEFAULT NULL;
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS real_reasons TEXT DEFAULT NULL;
CREATE INDEX IF NOT EXISTS idx_jobs_closed_at ON jobs (closed_at);
