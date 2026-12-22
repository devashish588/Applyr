-- 029: rule-based fit flags (PRD phase 2, R7), additive and idempotent.
--   fit_flags  JSON list of plain reasons a job does not suit the user
--              ("Senior role", "Outside India (...)"); '[]' = passes; NULL = not checked yet.
-- Discover hides jobs with flags unless "Show hidden jobs" is on.

ALTER TABLE jobs ADD COLUMN IF NOT EXISTS fit_flags TEXT DEFAULT NULL;
