-- 039: a job someone pasted is theirs alone.
-- The library is shared, so a pasted post (with its phone numbers and addresses, or
-- a made-up company) showed up in everyone's list. NULL = shared, as found on a job site.
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS private_to INTEGER REFERENCES users(id) ON DELETE CASCADE;
CREATE INDEX IF NOT EXISTS idx_jobs_private_to ON jobs (private_to) WHERE private_to IS NOT NULL;

-- Nobody wrote down who pasted the earlier ones: whoever saved it first, else the oldest account.
UPDATE jobs j
SET private_to = COALESCE((SELECT a.user_id FROM applications a WHERE a.job_id = j.id AND a.user_id IS NOT NULL ORDER BY a.id LIMIT 1),
                          (SELECT MIN(id) FROM users))
WHERE j.source IN ('walk_in', 'hiring_post') AND j.private_to IS NULL;
