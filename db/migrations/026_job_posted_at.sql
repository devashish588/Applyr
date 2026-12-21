-- 026: when a job was posted, as reported by its source (additive, idempotent).
-- Community job lists give each row an age ("3d"); Discover's "Date posted"
-- filter and "Newest" sort use COALESCE(posted_at, scraped_at), so rows from
-- sources without a posting date keep using the date Applyr found them.
-- Nullable, no default, no existing rows modified.

ALTER TABLE jobs ADD COLUMN IF NOT EXISTS posted_at TEXT DEFAULT NULL;
