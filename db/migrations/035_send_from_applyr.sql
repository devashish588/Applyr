-- 035: send outreach from Applyr with the resume attached, and look for contacts after a run.
-- Additive and idempotent.

-- The uploaded resume itself. Free hosts have no permanent disk, so the file on
-- the server is gone after a restart and could not be attached to an email.
CREATE TABLE IF NOT EXISTS resume_files (
    resume_id  INTEGER PRIMARY KEY REFERENCES resumes(id) ON DELETE CASCADE,
    data       BYTEA NOT NULL
);

-- Searches a run started by itself don't count toward the person's own daily limit.
ALTER TABLE contact_searches ADD COLUMN IF NOT EXISTS auto BOOLEAN NOT NULL DEFAULT FALSE;
