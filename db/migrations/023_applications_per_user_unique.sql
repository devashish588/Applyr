-- 023: applications uniqueness must include user_id for the shared discovery
-- pool (Phase 3): many users can each independently apply to the SAME shared
-- job, so (job_id, attempt_number) alone is no longer unique across users —
-- two different users' first attempt at the same job would collide.
-- Additive, idempotent, PostgreSQL/Neon safe.
--
-- Two partial unique indexes (mirrors the resumes active-index pattern in
-- 022_users.sql) rather than one UNIQUE(job_id, user_id, attempt_number):
-- a plain 3-column UNIQUE treats every NULL user_id as distinct, which would
-- silently DROP today's (job_id, attempt_number) duplicate-prevention for
-- legacy single-user rows. The partial indexes below preserve that exact
-- legacy guarantee while adding real per-user uniqueness for real accounts.

DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'applications_job_id_attempt_number_key'
    ) THEN
        ALTER TABLE applications DROP CONSTRAINT applications_job_id_attempt_number_key;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes WHERE indexname = 'uq_applications_job_attempt_legacy') THEN
        CREATE UNIQUE INDEX uq_applications_job_attempt_legacy ON applications(job_id, attempt_number) WHERE user_id IS NULL;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes WHERE indexname = 'uq_applications_job_user_attempt') THEN
        CREATE UNIQUE INDEX uq_applications_job_user_attempt ON applications(job_id, user_id, attempt_number) WHERE user_id IS NOT NULL;
    END IF;
END $$;
