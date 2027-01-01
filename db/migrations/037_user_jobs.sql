-- 037: what a job is to one person.
-- The job library is shared, but whether a job fits, its score, the match behind it
-- and hiding it belong to an account. They sat on the shared jobs row, so one
-- person's run or "Hide job" changed what everyone else saw.
-- Additive and idempotent: nothing on jobs is changed or removed. The jobs columns
-- stay in use only when the app runs without accounts.

CREATE TABLE IF NOT EXISTS user_jobs (
    user_id            INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    job_id             INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    fit_flags          TEXT,     -- JSON list of reasons it doesn't fit; '[]' = fits; NULL = not checked yet
    checked_for        TEXT,     -- which preferences and resume fit_flags was worked out for
    fit_score          INTEGER,
    match_details_json TEXT,
    status             TEXT,     -- found | skipped; drafts are in job_drafts
    hidden_at          TEXT,
    PRIMARY KEY (user_id, job_id)
);
CREATE INDEX IF NOT EXISTS idx_user_jobs_job ON user_jobs(job_id);

-- What is there now was worked out for the install's owner: the only account, or with
-- several the oldest one that has a resume. Runs once, while the table is empty.
INSERT INTO user_jobs (user_id, job_id, fit_flags, fit_score, match_details_json, status, hidden_at)
SELECT o.id, j.id, j.fit_flags, j.fit_score, j.match_details_json,
       CASE WHEN j.status IN ('draft', 'ready', 'sent') THEN 'found' ELSE j.status END, j.hidden_at
FROM jobs j CROSS JOIN (
    SELECT CASE WHEN (SELECT COUNT(*) FROM users) = 1 THEN (SELECT MIN(id) FROM users)
                ELSE (SELECT MIN(user_id) FROM resumes WHERE active = TRUE AND user_id IS NOT NULL) END AS id) o
WHERE o.id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM user_jobs)
ON CONFLICT DO NOTHING;

-- Prepare showed an empty page on every later visit: only pieces of what it built
-- were saved. Keep all of it, so opening it again shows the same work.
ALTER TABLE studio_runs ADD COLUMN IF NOT EXISTS context_json JSONB;
