# Applyr Database Migrations — Operator Runbook

All migrations are **PostgreSQL/Neon only**, **additive**, and **idempotent**
(`IF NOT EXISTS` guards). `scripts/migrate.py` runs the ones a database has not
had yet, and lists them in `schema_migrations`. The container runs it with
`--new-only`, which sets up an **empty** database and never touches one already
in use. `db/schema.sql` is legacy SQLite documentation — do not edit it for
migration work.

To update a database in use: GitHub → Actions → **Update database** → Run
workflow, or `python scripts/migrate.py`. To apply one file by hand:

## How to apply a migration

```sh
psql "$DATABASE_URL" -f db/migrations/<NNN_name>.sql
```

Use the isolated test database first:

```sh
psql "$TEST_DATABASE_URL" -f db/migrations/<NNN_name>.sql
```

Never point a migration at production without a verified test-database run.

## How to verify

```sql
SELECT EXISTS (
  SELECT FROM information_schema.tables WHERE table_name = '<table>'
);
```

Re-running a migration file must succeed without error (idempotency check).

## How to detect an incomplete/failed migration

- The verification query above returns `false`, or
- `psql` exits non-zero mid-file (earlier statements in the same `DO $$`
  block may have committed; simply re-run the file — guards make this safe).

## Pre-migration application behavior

Features backed by a not-yet-applied table fail open: API responses keep
their existing contracts (unknown/empty states), and no stack traces,
credentials, or partial writes reach the client.

---

## 012 — Opportunity Intelligence (`012_opportunity_intelligence.sql`)

1. **What it creates:** table `job_opportunity_intelligence`
   (`job_id` PK → `jobs(id)` cascade, `competition_intensity`,
   `background_fit_sensitivity`, `shortlisting_strictness`,
   `determination_status`, `evidence_json`, `confidence`, `computed_at`)
   plus index `idx_opp_intel_determination`.
2. **Why it is needed:** persists the three informational Opportunity
   Intelligence signals per canonical job so Job Details can serve them
   without recomputation. It never influences Match scores or Priority tiers.
3. **How to apply:** `psql "$DATABASE_URL" -f db/migrations/012_opportunity_intelligence.sql`
   (test DB first with `$TEST_DATABASE_URL`).
4. **How to verify:**
   ```sql
   SELECT EXISTS (
     SELECT FROM information_schema.tables
     WHERE table_name = 'job_opportunity_intelligence'
   );
   ```
   must return `true`; re-running the file must succeed.
5. **Before it is applied:** `GET /api/jobs/<id>/opportunity-intelligence`
   computes the foundation lazily per request (all `UNKNOWN` until the
   signal evaluators run) and persistence calls are skipped silently.
   `PRODUCTION MIGRATION APPLIED: NO` as of the Competition checkpoint.
6. **Incomplete/failed detection:** verification query returns `false`;
   re-run the file (safe — `IF NOT EXISTS` guards, no `DROP`, no data loss).

---

## 031 — Per-account profile and drafts (`031_per_user_data.sql`)

1. **What it creates:** `user_profiles` (one profile and preferences row per
   account) and `job_drafts` (drafted email, document paths and sent status per
   account and job). Adds `jobs.needs_review` where it is missing, and fills in
   the missing owner on existing interviews and follow-ups.
2. **Why it is needed:** all accounts shared one `profile.json`, and drafts and
   documents sat on the shared `jobs` row, so any account could read or send them.
3. **How to apply:** `psql "$DATABASE_URL" -f db/migrations/031_per_user_data.sql`
   (test DB first with `$TEST_DATABASE_URL`). Best run before deploying the code
   that uses it; the older code ignores the new tables.
4. **How to verify:** `SELECT to_regclass('user_profiles'), to_regclass('job_drafts');`
   must return both names; re-running the file must succeed.
5. **Existing drafts:** copied to the account when there is exactly one. With
   several accounts nobody can tell whose they are, so they stay on `jobs`, where
   signed-in accounts no longer see them. Nothing on `jobs` is changed or removed.
6. **Before it is applied:** signed-in accounts see no drafts, a run cannot save
   its drafts (it logs an error), and saving preferences returns 503. Nobody sees
   another account's data. Running without accounts is unaffected.

---

## 032 — Who started a run (`032_run_log_user.sql`)

1. **What it creates:** column `run_log.user_id`, the account that started the run.
2. **Why it is needed:** any account that knew a run id could read that run's log.
   Now only the account that started it and the owner can.
3. **How to apply:** `psql "$DATABASE_URL" -f db/migrations/032_run_log_user.sql`
   (test DB first with `$TEST_DATABASE_URL`). Best run before deploying the code
   that uses it; the older code ignores the new column.
4. **How to verify:** `SELECT user_id FROM run_log LIMIT 1;` must not fail;
   re-running the file must succeed.
5. **Existing runs:** keep no account, so only the owner reads their logs.
6. **Before it is applied:** runs start as before, but a warning is logged and
   only the owner can read a run's log. Running without accounts is unaffected.
