-- 030: follow-up tracker (PRD phase 3). Filled from Gmail message headers only.
ALTER TABLE outreach ADD COLUMN IF NOT EXISTS replied_at TIMESTAMPTZ;
ALTER TABLE outreach ADD COLUMN IF NOT EXISTS reply_subject TEXT;
ALTER TABLE users ADD COLUMN IF NOT EXISTS gmail_replies_synced_at TIMESTAMPTZ;
