-- 032: which account started a discovery run, so its log can be kept to that
-- account and the owner. NULL means nobody did (a scheduled run) or the run is
-- older than this column; those are the owner's. Additive and idempotent.
ALTER TABLE run_log ADD COLUMN IF NOT EXISTS user_id INTEGER REFERENCES users(id) ON DELETE SET NULL;
