-- Phase 6 — Studio chat-based refinement (additive, idempotent)
-- Persists the full cover letter text (previously computed but discarded) and
-- adds a chat log so a studio run can be iteratively refined.

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM information_schema.columns
        WHERE table_name = 'studio_runs' AND column_name = 'cover_letter_text'
    ) THEN
        ALTER TABLE studio_runs ADD COLUMN cover_letter_text TEXT;
    END IF;
END $$;

CREATE TABLE IF NOT EXISTS studio_chat_messages (
    id SERIAL PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    user_id INTEGER REFERENCES users(id) ON DELETE CASCADE,
    studio_run_id INTEGER REFERENCES studio_runs(id) ON DELETE SET NULL,
    role TEXT NOT NULL CHECK (role IN ('user','assistant')),
    content TEXT NOT NULL,
    created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_studio_chat_job_id ON studio_chat_messages(job_id);
CREATE INDEX IF NOT EXISTS idx_studio_chat_created_at ON studio_chat_messages(created_at);
