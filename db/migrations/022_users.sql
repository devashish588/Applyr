-- 022: Multi-user accounts (Google OAuth) + per-user data isolation.
-- Additive, idempotent, PostgreSQL/Neon safe — matches the style of 011_master_resume.sql.
-- jobs / job_sources / job_source_runs stay global (shared discovery pool, Phase 3).
-- Every other per-person table (resumes, applications, studio_runs, interviews,
-- follow_ups, feedback, human_decisions) gets a nullable user_id FK so existing
-- single-user rows (user_id NULL) keep working while the app is migrated to
-- multi-tenant routes in application code.

DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM information_schema.tables WHERE table_name='users') THEN
        CREATE TABLE users (
            id SERIAL PRIMARY KEY,
            google_sub TEXT UNIQUE NOT NULL,
            email TEXT NOT NULL,
            name TEXT,
            -- Fernet-encrypted LLM API key (BYOK). Never store plaintext.
            encrypted_llm_api_key TEXT,
            llm_provider TEXT,
            created_at TIMESTAMP NOT NULL DEFAULT NOW(),
            last_login_at TIMESTAMP
        );
        CREATE INDEX idx_users_email ON users(email);
    END IF;

    -- user_id columns on every per-person table, nullable for backward compat
    -- with existing single-user rows (NULL = legacy/owner data).
    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_name='resumes')
       AND NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='resumes' AND column_name='user_id') THEN
        ALTER TABLE resumes ADD COLUMN user_id INTEGER REFERENCES users(id) ON DELETE CASCADE;
    END IF;

    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_name='applications')
       AND NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='applications' AND column_name='user_id') THEN
        ALTER TABLE applications ADD COLUMN user_id INTEGER REFERENCES users(id) ON DELETE CASCADE;
    END IF;

    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_name='studio_runs')
       AND NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='studio_runs' AND column_name='user_id') THEN
        ALTER TABLE studio_runs ADD COLUMN user_id INTEGER REFERENCES users(id) ON DELETE CASCADE;
    END IF;

    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_name='interviews')
       AND NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='interviews' AND column_name='user_id') THEN
        ALTER TABLE interviews ADD COLUMN user_id INTEGER REFERENCES users(id) ON DELETE CASCADE;
    END IF;

    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_name='follow_ups')
       AND NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='follow_ups' AND column_name='user_id') THEN
        ALTER TABLE follow_ups ADD COLUMN user_id INTEGER REFERENCES users(id) ON DELETE CASCADE;
    END IF;

    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_name='feedback')
       AND NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='feedback' AND column_name='user_id') THEN
        ALTER TABLE feedback ADD COLUMN user_id INTEGER REFERENCES users(id) ON DELETE CASCADE;
    END IF;

    IF EXISTS (SELECT 1 FROM information_schema.tables WHERE table_name='human_decisions')
       AND NOT EXISTS (SELECT 1 FROM information_schema.columns WHERE table_name='human_decisions' AND column_name='user_id') THEN
        ALTER TABLE human_decisions ADD COLUMN user_id INTEGER REFERENCES users(id) ON DELETE CASCADE;
    END IF;

    -- Replace the single global "one active resume" constraint with
    -- "one active resume per user". Legacy NULL-user_id rows are exempt
    -- from this index (partial index only covers user_id IS NOT NULL rows);
    -- the old global unique index is dropped so it can no longer block a
    -- second user from having their own active resume.
    IF EXISTS (SELECT 1 FROM pg_indexes WHERE indexname='uq_resumes_single_active') THEN
        DROP INDEX uq_resumes_single_active;
    END IF;

    IF NOT EXISTS (SELECT 1 FROM pg_indexes WHERE indexname='uq_resumes_single_active_per_user') THEN
        CREATE UNIQUE INDEX uq_resumes_single_active_per_user ON resumes(user_id) WHERE active = TRUE AND user_id IS NOT NULL;
    END IF;

    -- Legacy single-user data (user_id IS NULL) can still have at most one
    -- active resume too, preserving today's behavior for anyone not yet
    -- migrated to an account.
    IF NOT EXISTS (SELECT 1 FROM pg_indexes WHERE indexname='uq_resumes_single_active_legacy') THEN
        CREATE UNIQUE INDEX uq_resumes_single_active_legacy ON resumes((active)) WHERE active = TRUE AND user_id IS NULL;
    END IF;
END $$;
