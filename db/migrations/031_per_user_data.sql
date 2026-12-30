-- 031: profile/preferences and application drafts belong to an account.
-- Before this, every account shared one profile.json, and drafted emails and
-- documents sat on the shared jobs row where any account could read or send them.
-- Additive and idempotent: nothing on jobs is changed or removed. The jobs
-- columns stay in use only when the app runs without accounts.

CREATE TABLE IF NOT EXISTS user_profiles (
    user_id      INTEGER PRIMARY KEY REFERENCES users(id) ON DELETE CASCADE,
    profile_json JSONB NOT NULL,
    updated_at   TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE TABLE IF NOT EXISTS job_drafts (
    user_id              INTEGER NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    job_id               INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    status               TEXT NOT NULL DEFAULT 'draft', -- draft | ready | sent
    email_subject        TEXT,
    email_body           TEXT,
    tailored_resume_path TEXT,
    cover_letter_path    TEXT,
    created_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    updated_at           TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    sent_at              TIMESTAMPTZ,
    PRIMARY KEY (user_id, job_id)
);

-- The drafts list filters on this; databases created from scratch never got it.
ALTER TABLE jobs ADD COLUMN IF NOT EXISTS needs_review INTEGER DEFAULT 0;

-- Existing drafts go to the account when there is exactly one, the first time
-- this runs. With several accounts nobody can tell whose they are, so they stay
-- on jobs, where signed-in accounts no longer see them.
INSERT INTO job_drafts (user_id, job_id, status, email_subject, email_body,
                        tailored_resume_path, cover_letter_path, sent_at)
SELECT u.id, j.id, j.status, j.email_subject, j.email_body, j.tailored_resume_path, j.cover_letter_path,
       CASE WHEN j.status = 'sent' AND j.applied_at ~ '^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}' THEN j.applied_at::timestamptz END
FROM jobs j CROSS JOIN users u
WHERE j.status IN ('draft', 'ready', 'sent')
  AND (SELECT COUNT(*) FROM users) = 1
  AND NOT EXISTS (SELECT 1 FROM job_drafts)
ON CONFLICT DO NOTHING;

-- Interviews and follow-ups were saved without their owner; take it from the application.
UPDATE interviews i SET user_id = a.user_id FROM applications a
WHERE a.id = i.application_id AND i.user_id IS NULL AND a.user_id IS NOT NULL;
UPDATE follow_ups f SET user_id = a.user_id FROM applications a
WHERE a.id = f.application_id AND f.user_id IS NULL AND a.user_id IS NOT NULL;
