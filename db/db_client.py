"""
DB Client — AutoApply AI
PostgreSQL wrapper using psycopg2 with connection pooling.
Call get_db() anywhere to get a singleton instance.
"""

import json
import logging
import os
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path

import psycopg2
from psycopg2 import pool, extras
from dotenv import load_dotenv

load_dotenv()

logger  = logging.getLogger(__name__)

# Written by a run for one person, but stored on the shared jobs row when the app
# is used without accounts. Signed-in accounts keep these in job_drafts instead.
PERSONAL_JOB_COLS = ("email_subject", "email_body", "tailored_resume_path", "cover_letter_path")


def _acting_user() -> int | None:
    """The account the current request or run is for; None without accounts."""
    from core.ai import keys as ai_keys
    return ai_keys.current_user()


DATABASE_URL = os.getenv("DATABASE_URL", "")
CACHE_DB = os.getenv("CACHE_DB_PATH", str(Path(__file__).parent.parent / "cache.db"))


class DBClient:
    _connection_pool = None
    _cache = {}
    _cache_ttl = 30  # seconds

    def __init__(self, database_url: str = DATABASE_URL):
        self.database_url = database_url
        if not database_url:
            raise ValueError("DATABASE_URL environment variable is required for PostgreSQL")
        self._init_disk_cache()
        self._warm_service_pool_in_background()  # overlaps the setup below
        self._init_pool()
        self._init_schema()
        self._ensure_recruiter_email_unique()
        self._warmup()

    # ── Local SQLite disk cache ────────────────────────────────────────────

    def _init_disk_cache(self):
        """Create the local SQLite cache database."""
        self._disk_db_path = CACHE_DB
        try:
            conn = sqlite3.connect(self._disk_db_path)
            conn.execute("""
                CREATE TABLE IF NOT EXISTS cache (
                    key TEXT PRIMARY KEY,
                    value TEXT,
                    expires_at REAL
                )
            """)
            conn.commit()
            conn.close()
            logger.info("[db] Local disk cache ready at %s", self._disk_db_path)
        except Exception as e:
            logger.warning("[db] Failed to init disk cache (non-fatal): %s", e)
            self._disk_db_path = None

    def _disk_get(self, key: str, ttl: int = 60):
        """Read from local SQLite cache if within TTL."""
        if not self._disk_db_path:
            return None
        try:
            conn = sqlite3.connect(self._disk_db_path)
            conn.row_factory = sqlite3.Row
            row = conn.execute(
                "SELECT value FROM cache WHERE key = ? AND expires_at > ?",
                (key, time.time())
            ).fetchone()
            conn.close()
            if row:
                return json.loads(row["value"])
        except Exception as e:
            logger.debug("[db] Disk cache read failed: %s", e)
        return None

    def _disk_set(self, key: str, value, ttl: int = 60):
        """Write to local SQLite cache."""
        if not self._disk_db_path:
            return
        try:
            conn = sqlite3.connect(self._disk_db_path)
            conn.execute(
                "INSERT OR REPLACE INTO cache (key, value, expires_at) VALUES (?, ?, ?)",
                (key, json.dumps(value), time.time() + ttl)
            )
            conn.commit()
            conn.close()
        except Exception as e:
            logger.debug("[db] Disk cache write failed: %s", e)

    def _disk_invalidate(self, key: str = None):
        """Invalidate a cache key, or all if key is None."""
        if not self._disk_db_path:
            return
        try:
            conn = sqlite3.connect(self._disk_db_path)
            if key:
                conn.execute("DELETE FROM cache WHERE key = ?", (key,))
            else:
                conn.execute("DELETE FROM cache")
            conn.commit()
            conn.close()
        except Exception as e:
            logger.debug("[db] Disk cache invalidate failed: %s", e)

    def _warmup(self):
        """Start the keepalive thread. The schema check has just used this pool, so it needs no ping."""
        self._start_keepalive()

    def _warm_service_pool_in_background(self):
        """Open the services' connection pool while this client sets itself up.

        The services that read resumes, applications and users borrow from
        db.pg_pool, and its first connection is a ~1.5-3 s TLS handshake to Neon
        that a fresh server's first request used to wait for."""
        import sys
        if "pytest" in sys.modules:
            return  # tests count and stub connections; don't open any behind their back
        threading.Thread(target=self._warm_service_pool, name="pg-pool-warmup", daemon=True).start()

    @staticmethod
    def _warm_service_pool():
        try:
            from core.services.application_service import _resolve_database_url
            from db import pg_pool
            url = _resolve_database_url()
            if url:
                pg_pool.connect(url, autocommit=True).close()  # close() returns it to the pool
        except Exception as e:
            logger.debug("[db] Service pool warmup skipped: %s", type(e).__name__)

    def _start_keepalive(self):
        """Ping Neon every 120s to prevent serverless idle timeout."""
        import threading
        def _ping():
            while True:
                time.sleep(120)
                try:
                    conn = self._conn()
                    with conn.cursor() as cur:
                        cur.execute("SELECT 1")
                    conn.commit()
                    self._put_conn(conn)
                except Exception:
                    pass
        t = threading.Thread(target=_ping, daemon=True)
        t.start()
        logger.debug("[db] Keepalive thread started (120s interval)")

    def _cache_get(self, key: str):
        """Return cached value if within TTL, else None."""
        entry = self._cache.get(key)
        if entry and (datetime.now() - entry["ts"]).seconds < self._cache_ttl:
            return entry["value"]
        return None

    def _cache_set(self, key: str, value):
        self._cache[key] = {"value": value, "ts": datetime.now()}

    def _cache_clear(self, key: str = None):
        if key:
            self._cache.pop(key, None)
        else:
            self._cache.clear()

    def _init_pool(self):
        if DBClient._connection_pool is None:
            try:
                DBClient._connection_pool = pool.ThreadedConnectionPool(
                    1, 25, dsn=self.database_url
                )
                logger.info("[db] PostgreSQL threaded connection pool created")
            except Exception as e:
                logger.error(f"[db] Failed to create connection pool: {e}")
                raise

    def _conn(self):
        conn = DBClient._connection_pool.getconn()
        conn.autocommit = False
        return conn

    def _put_conn(self, conn):
        DBClient._connection_pool.putconn(conn)

    def _read_conn(self):
        """A pooled connection for reads only. In autocommit psycopg2 sends no BEGIN
        and the pool needs no ROLLBACK when it comes back: one Neon round trip per
        query instead of three. _conn() turns autocommit off again for the next user."""
        conn = DBClient._connection_pool.getconn()
        conn.autocommit = True
        return conn

    def _probe_job_columns(self):
        """Which optional jobs columns the migrations have added, in one query.

        The three checks below used to cost a query each (plus BEGIN/ROLLBACK) on
        a fresh process's first feed. On failure nothing is cached, so the next
        call checks again."""
        conn = self._read_conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name = 'jobs' "
                            "AND column_name IN ('real_score', 'fit_flags', 'posted_at')")
                cols = {r[0] for r in cur.fetchall()}
        finally:
            self._put_conn(conn)
        self._trust_cols = "real_score" in cols
        self._fit_cols = "fit_flags" in cols
        self._posted_at_col = "posted_at" in cols

    def _init_schema(self):
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                # Check if tables exist first — saves 7 round-trips on warm starts
                cur.execute("SELECT EXISTS (SELECT FROM information_schema.tables WHERE table_name = 'jobs')")
                if cur.fetchone()[0]:
                    logger.debug("[db] Tables already exist, skipping schema init")
                    conn.commit()
                    return

                cur.execute("""
                    CREATE TABLE IF NOT EXISTS jobs (
                        id                   SERIAL PRIMARY KEY,
                        title                TEXT,
                        company              TEXT,
                        url                  TEXT UNIQUE,
                        source               TEXT,
                        location             TEXT,
                        type                 TEXT,
                        hr_email             TEXT,
                        jd_text              TEXT,
                        fit_score            INTEGER,
                        status               TEXT DEFAULT 'found',
                        scraped_at           TEXT,
                        applied_at           TEXT,
                        cover_letter_path    TEXT,
                        tailored_resume_path TEXT,
                        email_subject        TEXT,
                        email_body           TEXT,
                        match_details_json   TEXT,
                        canonical_id         TEXT,
                        last_seen_at         TEXT,
                        source_url_canonical TEXT,
                        source_reliability   TEXT,
                        is_duplicate_of      TEXT
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS run_log (
                        id            SERIAL PRIMARY KEY,
                        run_id        TEXT UNIQUE,
                        triggered_by  TEXT,
                        started_at    TEXT,
                        finished_at   TEXT,
                        jobs_found    INTEGER DEFAULT 0,
                        jobs_filtered INTEGER DEFAULT 0,
                        jobs_applied  INTEGER DEFAULT 0,
                        emails_sent   INTEGER DEFAULT 0,
                        errors_count  INTEGER DEFAULT 0,
                        status        TEXT DEFAULT 'running',
                        summary_json  TEXT
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS emails (
                        id                SERIAL PRIMARY KEY,
                        job_id            INTEGER,
                        hr_email          TEXT,
                        subject           TEXT,
                        body_text         TEXT,
                        status            TEXT DEFAULT 'drafted',
                        resume_path       TEXT,
                        cover_letter_path TEXT,
                        created_at        TEXT
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS pipeline_events (
                        id          SERIAL PRIMARY KEY,
                        run_id      TEXT NOT NULL,
                        timestamp   TEXT NOT NULL,
                        agent       TEXT,
                        step        TEXT,
                        status      TEXT DEFAULT 'running',
                        message     TEXT,
                        duration_ms INTEGER,
                        output_json TEXT,
                        error       TEXT,
                        pct         INTEGER
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS resume_data (
                        id          SERIAL PRIMARY KEY,
                        filename    TEXT,
                        file_size   INTEGER,
                        uploaded_at TEXT,
                        parsed_at   TEXT,
                        parse_status TEXT DEFAULT 'pending',
                        parsed_json TEXT,
                        skills_json TEXT,
                        roles_json  TEXT,
                        health_json TEXT
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS recruiters (
                        id          SERIAL PRIMARY KEY,
                        company     TEXT,
                        job_id      INTEGER,
                        name        TEXT,
                        role        TEXT,
                        department  TEXT,
                        email       TEXT,
                        confidence  INTEGER DEFAULT 0,
                        source      TEXT,
                        linkedin    TEXT,
                        contact_type TEXT,
                        rank_score  INTEGER DEFAULT 0,
                        discovered_at TEXT
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS startup_companies (
                        id                  SERIAL PRIMARY KEY,
                        company             TEXT,
                        domain              TEXT,
                        source              TEXT,
                        source_url          TEXT,
                        location            TEXT,
                        is_remote           BOOLEAN DEFAULT FALSE,
                        job_count           INTEGER DEFAULT 0,
                        resume_match_score  INTEGER DEFAULT 0,
                        role_match_score    INTEGER DEFAULT 0,
                        tech_stack_match    INTEGER DEFAULT 0,
                        experience_match    INTEGER DEFAULT 0,
                        remote_compatibility INTEGER DEFAULT 0,
                        overall_score       INTEGER DEFAULT 0,
                        matched_roles       TEXT,
                        matched_skills      TEXT,
                        keywords            TEXT,
                        summary             TEXT,
                        rank_reason         TEXT,
                        careers_page_url    TEXT,
                        discovered_at       TEXT
                    )
                """)
                cur.execute("""
                    CREATE TABLE IF NOT EXISTS application_tracker (
                        id                     SERIAL PRIMARY KEY,
                        company                TEXT,
                        role                   TEXT,
                        job_url                TEXT UNIQUE,
                        source                 TEXT,
                        date_applied           TEXT,
                        referral_contact       TEXT,
                        resume_version         TEXT,
                        cover_letter_version   TEXT,
                        email_status           TEXT DEFAULT 'pending',
                        application_status     TEXT DEFAULT 'saved',
                        follow_up_date         TEXT,
                        second_follow_up_date  TEXT,
                        notes                  TEXT,
                        ats_before             INTEGER DEFAULT 0,
                        ats_after              INTEGER DEFAULT 0,
                        careers_page_url       TEXT,
                        linkedin_message       TEXT,
                        created_at             TEXT,
                        updated_at             TEXT
                    )
                """)
            conn.commit()
            self._ensure_columns(conn, "jobs", {
                "source": "TEXT",
                "location": "TEXT",
                "type": "TEXT",
                "hr_email": "TEXT",
                "jd_text": "TEXT",
                "fit_score": "INTEGER",
                "status": "TEXT DEFAULT 'found'",
                "scraped_at": "TEXT",
                "applied_at": "TEXT",
                "cover_letter_path": "TEXT",
                "tailored_resume_path": "TEXT",
                "email_subject": "TEXT",
                "email_body": "TEXT",
                "match_details_json": "TEXT",
                "resume_version": "TEXT",
                "cover_letter_version": "TEXT",
                "email_status": "TEXT",
                "follow_up_date": "TEXT",
                "second_follow_up_date": "TEXT",
                "notes": "TEXT",
                "referral_contact": "TEXT",
                "application_status": "TEXT",
                "ats_before": "INTEGER DEFAULT 0",
                "ats_after": "INTEGER DEFAULT 0",
                "linkedin_message": "TEXT",
                "careers_page_url": "TEXT",
                "needs_review": "INTEGER DEFAULT 0",
                "canonical_id": "TEXT",
                "last_seen_at": "TEXT",
                "source_url_canonical": "TEXT",
                "source_reliability": "TEXT",
                "is_duplicate_of": "TEXT",
                "hidden_at": "TEXT",
                "exp_min_years": "REAL",
                "exp_max_years": "REAL",
            })
            self._ensure_columns(conn, "emails", {
                "job_id": "INTEGER",
                "hr_email": "TEXT",
                "subject": "TEXT",
                "body_text": "TEXT",
                "status": "TEXT DEFAULT 'drafted'",
                "resume_path": "TEXT",
                "cover_letter_path": "TEXT",
                "created_at": "TEXT",
            })
            self._ensure_columns(conn, "run_log", {
                "run_id": "TEXT",
                "triggered_by": "TEXT",
                "started_at": "TEXT",
                "finished_at": "TEXT",
                "jobs_found": "INTEGER DEFAULT 0",
                "jobs_filtered": "INTEGER DEFAULT 0",
                "jobs_applied": "INTEGER DEFAULT 0",
                "emails_sent": "INTEGER DEFAULT 0",
                "errors_count": "INTEGER DEFAULT 0",
                "status": "TEXT DEFAULT 'running'",
                "summary_json": "TEXT",
            })
            self._ensure_columns(conn, "recruiters", {
                "company": "TEXT",
                "job_id": "INTEGER",
                "name": "TEXT",
                "role": "TEXT",
                "department": "TEXT",
                "email": "TEXT",
                "confidence": "INTEGER DEFAULT 0",
                "source": "TEXT",
                "linkedin": "TEXT",
                "contact_type": "TEXT",
                "rank_score": "INTEGER DEFAULT 0",
                "discovered_at": "TEXT",
            })
            self._ensure_columns(conn, "startup_companies", {
                "company": "TEXT",
                "domain": "TEXT",
                "source": "TEXT",
                "source_url": "TEXT",
                "location": "TEXT",
                "is_remote": "BOOLEAN DEFAULT FALSE",
                "job_count": "INTEGER DEFAULT 0",
                "resume_match_score": "INTEGER DEFAULT 0",
                "role_match_score": "INTEGER DEFAULT 0",
                "tech_stack_match": "INTEGER DEFAULT 0",
                "experience_match": "INTEGER DEFAULT 0",
                "remote_compatibility": "INTEGER DEFAULT 0",
                "overall_score": "INTEGER DEFAULT 0",
                "matched_roles": "TEXT",
                "matched_skills": "TEXT",
                "keywords": "TEXT",
                "summary": "TEXT",
                "rank_reason": "TEXT",
                "careers_page_url": "TEXT",
                "discovered_at": "TEXT",
            })
            self._ensure_columns(conn, "application_tracker", {
                "company": "TEXT",
                "role": "TEXT",
                "job_url": "TEXT UNIQUE",
                "source": "TEXT",
                "date_applied": "TEXT",
                "referral_contact": "TEXT",
                "resume_version": "TEXT",
                "cover_letter_version": "TEXT",
                "email_status": "TEXT DEFAULT 'pending'",
                "application_status": "TEXT DEFAULT 'saved'",
                "follow_up_date": "TEXT",
                "second_follow_up_date": "TEXT",
                "notes": "TEXT",
                "ats_before": "INTEGER DEFAULT 0",
                "ats_after": "INTEGER DEFAULT 0",
                "careers_page_url": "TEXT",
                "linkedin_message": "TEXT",
                "created_at": "TEXT",
                "updated_at": "TEXT",
            })
        except Exception as e:
            conn.rollback()
            logger.error(f"[db] Schema init failed: {e}")
            raise
        finally:
            self._put_conn(conn)

    def _ensure_columns(self, conn, table: str, columns: dict[str, str]):
        with conn.cursor() as cur:
            cur.execute("""
                SELECT column_name FROM information_schema.columns
                WHERE table_name = %s
            """, (table,))
            existing = {row[0] for row in cur.fetchall()}
            for name, definition in columns.items():
                if name not in existing:
                    try:
                        cur.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
                    except Exception as e:
                        logger.warning(f"[db] Could not add column {name} to {table}: {e}")

    def _ensure_recruiter_email_unique(self):
        """Bug 3: enforce one row per recruiter email so re-runs can't insert dups.

        Runs on EVERY startup — NOT gated by the warm-start early-return in
        _init_schema() — so it applies to already-created tables. It normalizes
        existing emails (lowercase/trim; blank -> NULL), de-duplicates rows
        (keeping the lowest id per email), then creates the UNIQUE index that
        backs the ON CONFLICT (email) DO NOTHING in save_recruiter /
        save_company_contact. Retries because Neon can reset a cold connection
        mid-DDL. Never raises — recruiter discovery must not be blocked by it.
        """
        import time
        # Once the index exists, both insert paths (save_recruiter, save_company_contact)
        # store normalized emails and the index keeps them unique, so the full-table
        # UPDATE and DELETE below would change nothing. Skipping them takes ~1 s off
        # every start.
        try:
            conn = self._read_conn()
            try:
                with conn.cursor() as cur:
                    cur.execute("SELECT to_regclass('uq_recruiters_email') IS NOT NULL")
                    if cur.fetchone()[0]:
                        return
            finally:
                self._put_conn(conn)
        except Exception:
            pass  # fall through to the full check
        for attempt in range(3):
            conn = self._conn()
            try:
                with conn.cursor() as cur:
                    # Normalize: lowercase/trim; blank string -> NULL (NULLs never collide).
                    cur.execute("UPDATE recruiters SET email = NULLIF(lower(trim(email)), '')")
                    # Drop duplicate emails, keeping the lowest id per email.
                    cur.execute("""
                        DELETE FROM recruiters a
                        USING recruiters b
                        WHERE a.email IS NOT NULL
                          AND a.email = b.email
                          AND a.id > b.id
                    """)
                    cur.execute(
                        "CREATE UNIQUE INDEX IF NOT EXISTS uq_recruiters_email "
                        "ON recruiters (email)"
                    )
                conn.commit()
                self._put_conn(conn)
                return
            except Exception as e:
                try:
                    conn.rollback()
                    self._put_conn(conn)
                except Exception:
                    pass
                logger.warning(f"[db] ensure recruiters.email unique (attempt {attempt+1}/3): {e}")
                time.sleep(1.0)

    # ── Jobs ──────────────────────────────────────────────────────────────────
    def insert_job(self, job: dict, app_result: dict = None,
                   email: dict = None, status: str = "found"):
        self._disk_invalidate("all_jobs")
        now  = datetime.now().isoformat()
        # Compute canonical fields (deterministic, no LLM)
        try:
            from core.services.job_canonical_service import (
                canonicalize_url, compute_canonical_id, determine_source_reliability
            )
            url_raw = job.get("url")
            url_canon = canonicalize_url(url_raw)
            canon_id = compute_canonical_id(
                job.get("title"), job.get("company"), job.get("location"), url_raw
            )
            src_rel = determine_source_reliability(job.get("source"), url_raw)
        except Exception:
            url_canon = None
            canon_id = None
            src_rel = "neutral"
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                # 1) Same URL re-seen → update last_seen_at only
                existing_url = job.get("url")
                if existing_url:
                    cur.execute("SELECT id, scraped_at FROM jobs WHERE url = %s", (existing_url,))
                    row = cur.fetchone()
                    if row:
                        cur.execute(
                            "UPDATE jobs SET last_seen_at = %s, source_url_canonical = COALESCE(source_url_canonical, %s), source_reliability = COALESCE(source_reliability, %s) WHERE id = %s",
                            (now, url_canon, src_rel, row[0]),
                        )
                        if job.get("posted_at") and self.jobs_date_col() != "scraped_at":
                            cur.execute("UPDATE jobs SET posted_at = %s WHERE id = %s AND posted_at IS NULL",
                                        (job["posted_at"], row[0]))
                        conn.commit()
                        return
                # 2) Canonical duplicate check (conservative: host must match or url is fallback)
                is_dup_of = None
                if canon_id:
                    cur.execute(
                        "SELECT id, source_url_canonical, url FROM jobs WHERE canonical_id = %s AND is_duplicate_of IS NULL ORDER BY id ASC LIMIT 1",
                        (canon_id,),
                    )
                    canon_row = cur.fetchone()
                    if canon_row:
                        canon_id_existing, canon_url_canon, canon_url_raw = canon_row[0], canon_row[1], canon_row[2]
                        # Host comparison via canonical urls
                        try:
                            from urllib.parse import urlparse
                            def _host(u):
                                return urlparse(u).netloc.lower() if u else ""
                            incoming_host = _host(url_canon or "")
                            existing_host = _host(canon_url_canon or canon_url_raw or "")
                        except Exception:
                            incoming_host = existing_host = ""
                        # Only link if hosts match or incoming is fallback (no http)
                        incoming_is_fallback = not (job.get("url") or "").strip().lower().startswith("http")
                        if incoming_host == existing_host or incoming_is_fallback or not incoming_host or not existing_host:
                            is_dup_of = str(canon_id_existing)
                            # Update canonical's last_seen_at
                            cur.execute("UPDATE jobs SET last_seen_at = %s WHERE id = %s", (now, canon_id_existing))
                        else:
                            # Different host + same canonical_id → retain separate (avoid false merge)
                            is_dup_of = None
                # Phase 40: hidden-state inheritance — a rediscovered observation
                # of a hidden canonical family stays hidden (never auto-unhide).
                # Same-URL re-seen path above only touches last_seen_at, so it
                # can never clear hidden_at either.
                # Phase 42: deterministic experience metadata via the existing
                # parser chain (never LLM, never fabricated; NULL = unknown).
                # Same-URL re-seen path above only touches last_seen_at, so
                # valid metadata is never reset by rediscovery.
                exp_min_new, exp_max_new = None, None
                try:
                    from core.services.experience_bands import parse_min_max
                    exp_min_new, exp_max_new = parse_min_max(
                        job.get("description_snippet", job.get("jd_text", "")))
                except Exception:
                    exp_min_new, exp_max_new = None, None
                hidden_at_new = None
                if canon_id or is_dup_of:
                    try:
                        if canon_id:
                            cur.execute(
                                "SELECT hidden_at FROM jobs WHERE canonical_id = %s AND hidden_at IS NOT NULL LIMIT 1",
                                (canon_id,),
                            )
                            _hrow = cur.fetchone()
                            if _hrow:
                                hidden_at_new = _hrow[0]
                        if hidden_at_new is None and is_dup_of:
                            # Linked parent may carry hidden state even when
                            # canonical ids differ (cross-host linkage).
                            try:
                                _pid = int(is_dup_of)
                            except Exception:
                                _pid = None
                            if _pid is not None:
                                cur.execute("SELECT hidden_at FROM jobs WHERE id = %s", (_pid,))
                                _prow = cur.fetchone()
                                if _prow and _prow[0] is not None:
                                    hidden_at_new = _prow[0]
                    except Exception:
                        hidden_at_new = None
                cur.execute("""
                    INSERT INTO jobs
                    (title, company, url, source, location, type, hr_email,
                     fit_score, status, scraped_at, last_seen_at, applied_at,
                     jd_text, cover_letter_path, tailored_resume_path,
                     email_subject, email_body, needs_review,
                     canonical_id, source_url_canonical, source_reliability, is_duplicate_of,
                     hidden_at, exp_min_years, exp_max_years)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (url) DO NOTHING
                """, (
                    job.get("title"),
                    job.get("company"),
                    job.get("url") or f"{job.get('company')}-{job.get('title')}-{now}",
                    job.get("source"),
                    job.get("location"),
                    job.get("type"),
                    job.get("hr_email"),
                    (app_result or {}).get("fit_score"),
                    status,
                    now,
                    now,
                    now if status == "sent" else None,
                    job.get("description_snippet", job.get("jd_text", "")),
                    (app_result or {}).get("cover_letter_path"),
                    (app_result or {}).get("tailored_resume_path"),
                    (email or {}).get("subject"),
                    (email or {}).get("body"),
                    1 if job.get("needs_review") else 0,
                    canon_id,
                    url_canon,
                    src_rel,
                    is_dup_of,
                    hidden_at_new,
                    exp_min_new,
                    exp_max_new,
                ))
                # Real posting date when the source gives one (migration 026).
                if job.get("posted_at") and job.get("url") and \
                        self.jobs_date_col() != "scraped_at":
                    cur.execute("UPDATE jobs SET posted_at = %s WHERE url = %s AND posted_at IS NULL",
                                (job["posted_at"], job["url"]))
                # Real-job score for the new row (migration 028); the daily refresh adds liveness and reposts.
                if job.get("url") and self.jobs_has_trust():
                    try:
                        from core.services.job_trust import score as _trust_score, reasons_json
                        from core.services.job_liveness import read_from_board
                        _checked = None
                        if read_from_board(job["url"], job.get("source")):
                            _checked = now  # just read open on its company board: that is a live check
                            cur.execute("UPDATE jobs SET last_checked_at = %s WHERE url = %s AND last_checked_at IS NULL",
                                        (now, job["url"]))
                        _pts, _why = _trust_score({**job, "scraped_at": now, "last_checked_at": _checked,
                                                   "jd_text": job.get("jd_text") or job.get("description_snippet")})
                        cur.execute("UPDATE jobs SET real_score = %s, real_reasons = %s WHERE url = %s AND real_score IS NULL",
                                    (_pts, reasons_json(_why), job["url"]))
                        if self.jobs_has_fit_flags():
                            from core.services.fit_rules import check as _fit_check, fit_context
                            _prof, _res, _m = fit_context()
                            _flags = _fit_check({**job, "exp_min_years": exp_min_new}, _prof, _res, _m)
                            cur.execute("UPDATE jobs SET fit_flags = %s WHERE url = %s AND fit_flags IS NULL",
                                        (reasons_json(_flags), job["url"]))
                    except Exception as _e:
                        logger.debug(f"[db] trust score skipped: {_e}")
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"[db] insert_job failed: {e}")
        finally:
            self._put_conn(conn)

    def insert_jobs_batch(self, items: list, status: str = "skipped") -> int:
        """Save many new jobs in a few statements: the batch form of insert_job for
        jobs that need no AI (turned down by the fit rules). Same rules as insert_job:
        a URL already saved is only marked seen, a same-company copy on the same host
        links to its canonical job, a hidden job family stays hidden, and each row gets
        its experience years, posting date, real-job score and fit reasons.

        items: [(job dict, [fit reasons]), ...]. Returns rows inserted."""
        from psycopg2.extras import execute_values
        from urllib.parse import urlparse
        from core.services.job_canonical_service import canonicalize_url, compute_canonical_id, determine_source_reliability
        items = [(j, f) for j, f in items or [] if j.get("url")]
        if not items:
            return 0
        self._disk_invalidate("all_jobs")
        now = datetime.now().isoformat()
        host = lambda u: urlparse(u).netloc.lower() if u else ""
        rows = []
        for job, flags in items:
            try:
                url_canon = canonicalize_url(job["url"])
                cid = compute_canonical_id(job.get("title"), job.get("company"), job.get("location"), job["url"])
                rel = determine_source_reliability(job.get("source"), job["url"])
            except Exception:
                url_canon, cid, rel = None, None, "neutral"
            rows.append({"job": job, "flags": flags or [], "url_canon": url_canon, "cid": cid, "rel": rel})
        has_trust, has_fit = self.jobs_has_trust(), self.jobs_has_fit_flags()
        has_posted = self.jobs_date_col() != "scraped_at"
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                urls = [r["job"]["url"] for r in rows]
                cur.execute("SELECT url FROM jobs WHERE url = ANY(%s)", (urls,))
                seen = {u for (u,) in cur.fetchall()}
                if seen:  # already saved: only mark seen, like insert_job's first step
                    cur.execute("UPDATE jobs SET last_seen_at = %s WHERE url = ANY(%s)", (now, list(seen)))
                rows = [r for r in rows if r["job"]["url"] not in seen]
                out, batch_urls = [], set()
                for r in rows:  # one row per URL even if the batch repeats it
                    if r["job"]["url"] not in batch_urls:
                        batch_urls.add(r["job"]["url"]); out.append(r)
                rows = out
                cids = list({r["cid"] for r in rows if r["cid"]})
                canon, hidden = {}, {}
                if cids:
                    cur.execute("SELECT DISTINCT ON (canonical_id) canonical_id, id, source_url_canonical, url FROM jobs "
                                "WHERE canonical_id = ANY(%s) AND is_duplicate_of IS NULL ORDER BY canonical_id, id", (cids,))
                    canon = {c: (i, uc, ur) for c, i, uc, ur in cur.fetchall()}
                    cur.execute("SELECT DISTINCT ON (canonical_id) canonical_id, hidden_at FROM jobs "
                                "WHERE canonical_id = ANY(%s) AND hidden_at IS NOT NULL ORDER BY canonical_id, id", (cids,))
                    hidden = dict(cur.fetchall())
                touched = []
                for r in rows:
                    r["dup"], r["hidden"] = None, hidden.get(r["cid"])
                    c = canon.get(r["cid"])
                    if c:
                        a, b = host(r["url_canon"] or ""), host(c[1] or c[2] or "")
                        if a == b or not a or not b:
                            r["dup"] = str(c[0]); touched.append(c[0])
                if touched:
                    cur.execute("UPDATE jobs SET last_seen_at = %s WHERE id = ANY(%s)", (now, touched))
                # Only one canonical row per job identity is allowed (uq_jobs_canonical_id_canonical).
                # The first copy in the batch becomes canonical; later copies on the same site link
                # to it (insert_job does this one save at a time); copies on another site are left
                # out, as insert_job's insert fails for them.
                first_of, kept = {}, []
                for r in rows:
                    r["link_to"] = None
                    if r["dup"] or not r["cid"]:
                        kept.append(r); continue
                    f = first_of.get(r["cid"])
                    if f is None:
                        first_of[r["cid"]] = r; kept.append(r)
                    elif host(r["url_canon"] or "") == host(f["url_canon"] or "") or not r["url_canon"] or not f["url_canon"]:
                        r["link_to"] = f["job"]["url"]; kept.append(r)
                rows = kept
                from core.services.experience_bands import parse_min_max
                from core.services.job_trust import score as trust_score, reasons_json
                from core.services.job_liveness import read_from_board
                fit = None
                if has_fit:
                    try:
                        from core.services.fit_rules import check as fit_check, fit_context
                        fit = (fit_check, fit_context())
                    except Exception:
                        fit = None
                values = []
                for r in rows:
                    j = r["job"]
                    text = j.get("description_snippet", j.get("jd_text", "")) or ""
                    try:
                        lo, hi = parse_min_max(text)
                    except Exception:
                        lo, hi = None, None
                    if fit and lo is not None and not r["flags"]:
                        # The job passed the rules before its years were parsed: check again with them.
                        try:
                            r["flags"] = fit[0]({**j, "exp_min_years": lo}, *fit[1])
                        except Exception:
                            pass
                    checked = now if read_from_board(j["url"], j.get("source")) else None
                    pts, why = trust_score({**j, "scraped_at": now, "last_checked_at": checked,
                                            "jd_text": j.get("jd_text") or j.get("description_snippet")})
                    values.append((j.get("title"), j.get("company"), j["url"], j.get("source"), j.get("location"),
                                   j.get("type"), j.get("hr_email"), status, now, now, text,
                                   1 if j.get("needs_review") else 0, r["cid"], r["url_canon"], r["rel"], r["dup"],
                                   r["hidden"], lo, hi, j.get("posted_at") or None, checked,
                                   pts, reasons_json(why), reasons_json(r["flags"])))
                cols = ["title", "company", "url", "source", "location", "type", "hr_email", "status", "scraped_at",
                        "last_seen_at", "jd_text", "needs_review", "canonical_id", "source_url_canonical",
                        "source_reliability", "is_duplicate_of", "hidden_at", "exp_min_years", "exp_max_years",
                        "posted_at", "last_checked_at", "real_score", "real_reasons", "fit_flags"]
                keep = [i for i, c in enumerate(cols) if not (
                    (c == "posted_at" and not has_posted) or
                    (c in ("last_checked_at", "real_score", "real_reasons") and not has_trust) or
                    (c == "fit_flags" and not has_fit))]
                inserted = 0
                sql = (f"INSERT INTO jobs ({', '.join(cols[i] for i in keep)}) VALUES %s "
                       f"ON CONFLICT DO NOTHING RETURNING id, url")
                dup_at = cols.index("is_duplicate_of")
                first = [v for r, v in zip(rows, values) if not r["link_to"]]
                later = [(r, v) for r, v in zip(rows, values) if r["link_to"]]
                ids = {}
                if first:
                    got = execute_values(cur, sql, [tuple(v[i] for i in keep) for v in first], page_size=500, fetch=True)
                    ids = {u: i for i, u in got}
                    inserted += len(got)
                linked = [tuple((str(ids[r["link_to"]]) if i == dup_at else v[i]) for i in keep)
                          for r, v in later if r["link_to"] in ids]
                if linked:
                    inserted += len(execute_values(cur, sql, linked, page_size=500, fetch=True))
            conn.commit()
            return inserted
        except Exception:
            conn.rollback()
            raise
        finally:
            self._put_conn(conn)

    def update_job_result(self, url: str, app_result: dict = None, email: dict = None,
                          status: str = "skipped") -> bool:
        """Fill in a saved job's AI result: score, status and any drafted files and email.
        Returns False when no job has this URL (the caller then inserts it)."""
        if not url:
            return False
        self._disk_invalidate("all_jobs")
        app_result, email = app_result or {}, email or {}
        now = datetime.now().isoformat()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    UPDATE jobs SET fit_score = COALESCE(%s, fit_score), status = %s,
                           cover_letter_path = COALESCE(%s, cover_letter_path),
                           tailored_resume_path = COALESCE(%s, tailored_resume_path),
                           email_subject = COALESCE(%s, email_subject),
                           email_body = COALESCE(%s, email_body),
                           hr_email = COALESCE(hr_email, %s),
                           applied_at = CASE WHEN %s = 'sent' THEN %s ELSE applied_at END
                    WHERE url = %s
                """, (app_result.get("fit_score"), status, app_result.get("cover_letter_path"),
                      app_result.get("tailored_resume_path"), email.get("subject"), email.get("body"),
                      email.get("to"), status, now, url))
                hit = cur.rowcount > 0
            conn.commit()
            return hit
        except Exception:
            conn.rollback()
            raise
        finally:
            self._put_conn(conn)

    def unscored_jobs(self, limit: int = 500, exclude_urls=()) -> list[dict]:
        """Saved jobs still waiting for an AI score (status 'found', no fit_score),
        newest first; hidden, closed and duplicate rows are left out."""
        date = "posted_at, " if self.jobs_date_col() != "scraped_at" else ""
        open_only = "AND closed_at IS NULL" if self.jobs_has_trust() else ""
        conn = self._conn()
        try:
            with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
                cur.execute(f"""
                    SELECT title, company, url, source, location, type, hr_email, jd_text,
                           {date}scraped_at FROM jobs
                    WHERE status = 'found' AND fit_score IS NULL AND hidden_at IS NULL
                      {open_only} AND is_duplicate_of IS NULL
                      AND NOT (url = ANY(%s))
                    ORDER BY scraped_at DESC LIMIT %s
                """, (list(exclude_urls), limit))
                rows = [dict(r) for r in cur.fetchall()]
            conn.rollback()
            for r in rows:
                r["description_snippet"] = r.get("jd_text") or ""
            return rows
        finally:
            self._put_conn(conn)

    def update_job_company(self, job_id: int, company: str) -> bool:
        """Set a corrected company name and clear the needs_review flag (Bug 2)."""
        self._disk_invalidate("all_jobs")
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "UPDATE jobs SET company = %s, needs_review = 0 WHERE id = %s",
                    (company, job_id),
                )
            conn.commit()
            return True
        except Exception as e:
            conn.rollback()
            logger.error(f"[db] update_job_company failed: {e}")
            return False
        finally:
            self._put_conn(conn)

    def mark_job_applied(self, job_id: int, subject: str = None, body: str = None) -> bool:
        """Mark a job as sent/applied (Bug 3), persisting any edited email content.
        For a signed-in account only its own draft is marked, not the shared job."""
        uid = _acting_user()
        if uid is not None:
            return self.save_job_draft(job_id, uid, status="sent", email_subject=subject, email_body=body)
        self._disk_invalidate("all_jobs")
        now = datetime.now().isoformat()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    UPDATE jobs
                    SET status = 'sent',
                        applied_at = %s,
                        email_subject = COALESCE(%s, email_subject),
                        email_body = COALESCE(%s, email_body)
                    WHERE id = %s
                """, (now, subject, body, job_id))
            conn.commit()
            return True
        except Exception as e:
            conn.rollback()
            logger.error(f"[db] mark_job_applied failed: {e}")
            return False
        finally:
            self._put_conn(conn)

    def url_exists(self, url: str) -> bool:
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM jobs WHERE url = %s", (url,))
                return cur.fetchone() is not None
        finally:
            self._put_conn(conn)

    def urls_exist(self, urls: list) -> set:
        """Batched url_exists (Phase 31): one round-trip for N URLs.

        Returns the subset of `urls` already present in jobs. Read-only;
        result is identical to calling url_exists() per URL (exact-equality
        predicate, no writes). Empty input returns empty set.
        """
        urls = [u for u in (urls or []) if u]
        if not urls:
            return set()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT url FROM jobs WHERE url = ANY(%s)", (urls,))
                return {r[0] for r in cur.fetchall()}
        finally:
            self._put_conn(conn)

    def job_exists(self, url: str) -> bool:
        return self.url_exists(url)

    def email_exists_for_company(self, company: str) -> bool:
        uid = _acting_user()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                if uid is not None:
                    cur.execute("SELECT 1 FROM job_drafts d JOIN jobs j ON j.id = d.job_id "
                                "WHERE d.user_id = %s AND lower(j.company) = lower(%s) LIMIT 1", (uid, company))
                    return cur.fetchone() is not None
                cur.execute("""
                    SELECT id FROM jobs
                    WHERE lower(company) = lower(%s)
                    AND status IN ('sent', 'draft', 'ready')
                    LIMIT 1
                """, (company,))
                return cur.fetchone() is not None
        finally:
            self._put_conn(conn)

    def get_jobs_by_company(self, company: str) -> list[dict]:
        conn = self._conn()
        try:
            with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
                cur.execute("""
                    SELECT * FROM jobs
                    WHERE lower(company) = lower(%s)
                    ORDER BY scraped_at DESC
                """, (company,))
                return self.own_view([dict(r) for r in cur.fetchall()], conn)
        finally:
            self._put_conn(conn)

    @staticmethod
    def _active_jobs_where(q: str | None = None, experience: str | None = None,
                           include_hidden: bool = True, canonical_only: bool = False,
                           company: str | None = None, filters: dict | None = None,
                           date_col: str = "scraped_at"):
        """Shared WHERE builder for active job retrieval (Phase 43/44).

        Single source for the hidden / canonical / search / experience /
        company predicates used by get_all_jobs, get_jobs_page,
        count_jobs_filtered, and get_feed_candidates, so COUNT and SELECT can
        never disagree. Returns (where_sql_without_WHERE, params, filtered?).
        Empty string = no filter.
        """
        from core.services.experience_bands import normalize_band, experience_where
        _q = (q or "").strip()
        _band = normalize_band(experience)
        _company = (company or "").strip()
        _where = []
        _params: list = []
        if not include_hidden:
            _where.append("hidden_at IS NULL")
        if canonical_only:
            # Active-library semantics: canonical rows only. Production data
            # holds NULL or numeric-id strings (never ""/"0"), matching the
            # frontend falsy-strip exactly.
            _where.append("is_duplicate_of IS NULL")
        if _q:
            _esc = _q.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            _where.append("(title ILIKE %s ESCAPE '\\' OR company ILIKE %s ESCAPE '\\' OR jd_text ILIKE %s ESCAPE '\\' OR location ILIKE %s ESCAPE '\\')")
            _params.extend([f"%{_esc}%"] * 4)
        if _company:
            _cesc = _company.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            _where.append("company ILIKE %s ESCAPE '\\'")
            _params.append(f"%{_cesc}%")
        _exp_clause, _exp_params = experience_where(_band)
        if _exp_clause:
            _where.append(_exp_clause)
            _params.extend(_exp_params)
        # Discover filters (job type, date posted, location, category, big tech).
        _f_clauses: list = []
        if filters:
            from core.services.job_filters import clauses as _filter_clauses
            _f_clauses, _f_params = _filter_clauses(date_col=date_col, **filters)
            _where.extend(_f_clauses)
            _params.extend(_f_params)
        return (" AND ".join(_where), _params,
                bool(_q) or _band != "all" or bool(_company) or bool(_f_clauses))

    def get_all_jobs(self, limit: int = 100, conn=None, include_hidden: bool = True,
                       q: str | None = None, experience: str | None = None) -> list[dict]:
        # Phase 40: active-discovery callers pass include_hidden=False so hidden
        # jobs never consume result-cap slots. Default True preserves every
        # existing caller (analytics/history).
        # Phase 42: q/experience filters apply in SQL BEFORE the cap (never
        # post-filter a capped slice). Filtered variants bypass the disk cache
        # (unbounded query space; user-paced freshness); the hot default path
        # keeps its keyed cache.
        _where, _params, _filtered = self._active_jobs_where(q, experience, include_hidden, False)
        _ckey = f"all_jobs_{limit}_{1 if include_hidden else 0}"
        if not _filtered:
            cached = self._disk_get(_ckey, ttl=300) if limit <= 100 else None
            if cached is not None:
                return self.own_view(cached[:limit], conn)
        _sql = "SELECT * FROM jobs"
        if _where:
            _sql += " WHERE " + _where
        # Stable order: existing scraped_at DESC first, id DESC tiebreak.
        # The id tiebreak makes equal timestamps deterministic (required for
        # reliable page navigation); it changes no well-defined ordering.
        _sql += " ORDER BY scraped_at DESC, id DESC LIMIT %s"
        _params.append(limit)
        conn, close = self._resolve_conn(conn)
        try:
            with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
                cur.execute(_sql, tuple(_params))
                rows = [dict(r) for r in cur.fetchall()]
                if limit <= 100 and not _filtered:
                    self._disk_set(_ckey, rows, ttl=300)
                return self.own_view(rows, conn)
        finally:
            if close:
                self._put_conn(conn)

    def count_jobs_filtered(self, q: str | None = None, experience: str | None = None,
                            include_hidden: bool = False, canonical_only: bool = False) -> int:
        """Exact filtered total for active-discovery counts (Phase 42/43).

        Same predicates as the retrieval paths, no LIMIT. Defaults to the
        active (visible) set; never used for library totals. Pass
        canonical_only=True for the paginated active-library universe.
        """
        _where, _params, _filtered = self._active_jobs_where(q, experience, include_hidden, canonical_only)
        _ = _filtered
        _sql = "SELECT COUNT(*) FROM jobs"
        if _where:
            _sql += " WHERE " + _where
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(_sql, tuple(_params))
                return int(cur.fetchone()[0] or 0)
        finally:
            self._put_conn(conn)

    def jobs_has_trust(self) -> bool:
        """True once migration 028 has added closed_at / real_score."""
        if getattr(self, "_trust_cols", None) is None:
            try:
                self._probe_job_columns()
            except Exception:
                return False  # retry detection next call
        return self._trust_cols

    def jobs_has_fit_flags(self) -> bool:
        """True once migration 029 has added fit_flags."""
        if getattr(self, "_fit_cols", None) is None:
            try:
                self._probe_job_columns()
            except Exception:
                return False
        return self._fit_cols

    def trust_where(self, show_hidden: bool = False) -> str:
        """Closed jobs, jobs under the real-job threshold (PRD R2-R4) and jobs that fail the
        fresher / India / role rules (R7) stay out of Discover."""
        if show_hidden or not self.jobs_has_trust():
            return ""
        from core.services.job_trust import HIDE_BELOW
        where = f"closed_at IS NULL AND (real_score IS NULL OR real_score >= {int(HIDE_BELOW)})"
        if self.jobs_has_fit_flags():
            where += " AND (fit_flags IS NULL OR fit_flags = '[]')"
        return where

    def jobs_date_col(self) -> str:
        """COALESCE(posted_at, scraped_at) once migration 026 has added posted_at."""
        if getattr(self, "_posted_at_col", None) is None:
            try:
                self._probe_job_columns()
            except Exception:
                return "scraped_at"  # retry detection next call
        return "COALESCE(posted_at, scraped_at)" if self._posted_at_col else "scraped_at"

    def shown_where(self) -> str:
        """The jobs Discover shows by default: canonical, not hidden, and past the
        real-job and fit checks. The PRD targets (dated, checked live) are measured on these."""
        where, _params, _ = self._active_jobs_where(None, None, include_hidden=False, canonical_only=True)
        trust = self.trust_where(False)
        return " AND ".join(x for x in (where, trust) if x) or "TRUE"

    def get_jobs_page(self, q: str | None = None, experience: str | None = None,
                      page: int = 1, page_size: int = 100,
                      filters: dict | None = None, sort: str | None = None,
                      show_hidden: bool = False) -> dict:
        """Server-side active-library page (Phase 43).

        Flow: canonical + visible base -> search -> experience -> exact COUNT
        -> stable sort -> OFFSET/LIMIT. Hidden jobs never consume page slots;
        duplicates are excluded per active-library semantics (callers that
        need raw rows use get_all_jobs). No caching (user-paced freshness).
        Returns {"jobs", "filtered_total", "page", "page_size"}.
        """
        _page = max(1, int(page))
        _size = max(1, min(100, int(page_size)))
        from core.services.job_filters import order_by
        _date = self.jobs_date_col()
        _where, _params, _filtered = self._active_jobs_where(
            q, experience, include_hidden=False, canonical_only=True,
            filters=filters, date_col=_date)
        _ = _filtered
        _trust = self.trust_where(show_hidden)
        if _trust:
            _where = f"{_where} AND {_trust}" if _where else _trust
        _base = f"FROM jobs WHERE {_where}" if _where else "FROM jobs"
        conn = self._conn()
        try:
            with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
                cur.execute(f"SELECT COUNT(*) AS n {_base}", tuple(_params))
                total = int(cur.fetchone()["n"] or 0)
                cur.execute(
                    f"SELECT * {_base} ORDER BY {order_by(sort, _date)} LIMIT %s OFFSET %s",
                    tuple(_params) + (_size, (_page - 1) * _size),
                )
                rows = [dict(r) for r in cur.fetchall()]
                return {"jobs": self.own_view(rows, conn), "filtered_total": total, "page": _page, "page_size": _size}
        finally:
            self._put_conn(conn)

    def get_feed_candidates(self, company: str | None = None, conn=None) -> list[dict]:
        """Full eligible feed universe for global ranking (Phase 44).

        Canonical + visible rows (hidden excluded, duplicates excluded),
        optional server-side company filter, stable id ASC input order (final
        order comes from priority rank, not recency). No LIMIT — the caller
        ranks globally then slices the requested page. Full rows: the rank
        path needs title/location/jd_text plus persisted baselines.
        """
        _where, _params, _filtered = self._active_jobs_where(
            None, None, include_hidden=False, canonical_only=True, company=company)
        _ = _filtered
        _trust = self.trust_where(False)
        if _trust:
            _where = f"{_where} AND {_trust}" if _where else _trust
        _sql = "SELECT * FROM jobs"
        if _where:
            _sql += " WHERE " + _where
        _sql += " ORDER BY id ASC"
        conn, close = (conn, False) if conn is not None else (self._read_conn(), True)
        try:
            with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
                cur.execute(_sql, tuple(_params))
                return self.own_view([dict(r) for r in cur.fetchall()], conn)
        finally:
            if close:
                self._put_conn(conn)

    def _hide_family_ids(self, cur, job_id: int):
        """Resolve the stored hide family for a job (Phase 40).

        Family = rows sharing the job's canonical_id (same-host observations
        and linked duplicates) plus rows whose is_duplicate_of chain leads
        into the family (BFS, depth-capped). Pure stored linkage — no
        heuristic cross-host matching (cross-host rows are separate
        canonicals by canonical_id design). Returns (root_id, [member ids]).
        """
        from core.services.job_canonical_service import resolve_canonical_target
        cur.execute("SELECT id, canonical_id, is_duplicate_of FROM jobs WHERE id = %s", (job_id,))
        row = cur.fetchone()
        if not row:
            return None, []
        _jid, canon_id, _dup = row[0], row[1], row[2]
        root_id = job_id
        members: set[int] = {int(job_id)}
        canons: set[str] = set()
        if not canon_id:
            return root_id, [int(job_id)]
        canons.add(str(canon_id))
        try:
            resolved = resolve_canonical_target(cur.connection, canon_id, int(job_id))
        except Exception:
            resolved = None
        if resolved:
            root_id = resolved
            members.add(int(resolved))
        # Expand to fixpoint: same-canonical rows + is_duplicate_of children.
        for _ in range(10):
            grown = False
            cur.execute(
                "SELECT id, canonical_id, is_duplicate_of FROM jobs WHERE canonical_id = ANY(%s)",
                (list(canons),),
            )
            for rid, rc, _rd in cur.fetchall():
                if int(rid) not in members:
                    members.add(int(rid))
                    grown = True
                if rc and str(rc) not in canons:
                    canons.add(str(rc))
                    grown = True
            cur.execute(
                "SELECT id, canonical_id FROM jobs WHERE is_duplicate_of = ANY(%s)",
                ([str(m) for m in members],),
            )
            for rid, rc in cur.fetchall():
                if int(rid) not in members:
                    members.add(int(rid))
                    grown = True
                if rc and str(rc) not in canons:
                    canons.add(str(rc))
                    grown = True
            if not grown:
                break
        if root_id == job_id:
            cur.execute(
                "SELECT id FROM jobs WHERE canonical_id = %s AND (is_duplicate_of IS NULL OR is_duplicate_of IN ('', '0')) ORDER BY id ASC LIMIT 1",
                (canon_id,),
            )
            rrow = cur.fetchone()
            if rrow:
                root_id = rrow[0]
        return root_id, sorted(members)

    def set_job_hidden(self, job_id: int, hidden: bool = True) -> dict:
        """Hide/unhide a canonical opportunity family (Phase 40, reversible).

        Family membership is stored linkage only (same canonical_id plus
        is_duplicate_of chains, resolved by _hide_family_ids). Never deletes;
        never touches applications, status, attribution, or scores.
        Idempotent: re-hiding (or re-unhiding) succeeds with affected=0.
        Returns {"job_id", "canonical_job_id", "hidden", "affected"}.
        """
        now = datetime.now(timezone.utc).isoformat()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                root_id, members = self._hide_family_ids(cur, job_id)
                if root_id is None:
                    return {"job_id": job_id, "canonical_job_id": None, "hidden": hidden, "affected": 0, "found": False}
                # State predicates (not rowcount matching): re-hiding an
                # already-hidden family (or re-unhiding a visible one) is
                # a successful no-op with affected=0 (idempotency).
                value = now if hidden else None
                state_pred = "hidden_at IS NULL" if hidden else "hidden_at IS NOT NULL"
                cur.execute(
                    f"UPDATE jobs SET hidden_at = %s WHERE id = ANY(%s) AND {state_pred}",
                    (value, members),
                )
                affected = cur.rowcount
            conn.commit()
            self._disk_invalidate("all_jobs_100_1")
            self._disk_invalidate("all_jobs_100_0")
            self._disk_invalidate("all_jobs")
            return {"job_id": job_id, "canonical_job_id": root_id, "hidden": hidden,
                    "affected": affected, "found": True}
        except Exception as e:
            conn.rollback()
            logger.error(f"[db] set_job_hidden failed: {e}")
            return {"job_id": job_id, "canonical_job_id": None, "hidden": hidden,
                    "affected": 0, "found": False, "error": str(e)[:200]}
        finally:
            self._put_conn(conn)

    # ── Per-account drafts (migration 031) ────────────────────────────────────
    def save_job_draft(self, job_id: int, user_id: int, status: str = "draft", **fields) -> bool:
        """Create or update this account's draft for a job. Fields left out (or None) keep their value."""
        vals = [fields.pop(c, None) for c in PERSONAL_JOB_COLS]
        if fields:
            raise TypeError(f"unknown draft fields: {sorted(fields)}")
        cols = ", ".join(PERSONAL_JOB_COLS)
        keep = ", ".join(f"{c} = COALESCE(EXCLUDED.{c}, job_drafts.{c})" for c in PERSONAL_JOB_COLS)
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    f"INSERT INTO job_drafts (user_id, job_id, status, sent_at, {cols}) "
                    "VALUES (%s, %s, %s, CASE WHEN %s = 'sent' THEN NOW() END, %s, %s, %s, %s) "
                    f"ON CONFLICT (user_id, job_id) DO UPDATE SET status = EXCLUDED.status, "
                    f"sent_at = COALESCE(EXCLUDED.sent_at, job_drafts.sent_at), updated_at = NOW(), {keep}",
                    (user_id, job_id, status, status, *vals))
            conn.commit()
            return True
        except Exception as e:
            conn.rollback()
            logger.error("[db] save_job_draft failed (has migration 031 been run?): %s", type(e).__name__)
            return False
        finally:
            self._put_conn(conn)

    def _own_drafts(self, user_id: int, job_ids: list[int], conn=None) -> dict[int, dict]:
        """{job_id: draft} for this account. Empty before migration 031."""
        conn, close = self._resolve_conn(conn)
        try:
            with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
                cur.execute(f"SELECT job_id, status, sent_at, {', '.join(PERSONAL_JOB_COLS)} FROM job_drafts "
                            "WHERE user_id = %s AND job_id = ANY(%s)", (user_id, job_ids))
                return {r["job_id"]: dict(r) for r in cur.fetchall()}
        except psycopg2.Error as e:
            conn.rollback()
            logger.warning("[db] drafts unavailable (has migration 031 been run?): %s", type(e).__name__)
            return {}
        finally:
            if close:
                self._put_conn(conn)

    def own_view(self, jobs: list[dict], conn=None) -> list[dict]:
        """Shared job rows as the acting account may see them (edited in place).

        Drafts, documents and sent status come from its own job_drafts row, and a
        saved match made from someone else's resume is dropped (it is then worked
        out again). Without accounts the rows are returned untouched."""
        uid = _acting_user()
        if uid is None or not jobs:
            return jobs
        from core.ai import keys as ai_keys
        drafts = self._own_drafts(uid, [j["id"] for j in jobs], conn)
        mine, anyones = f'"_resume_version": "u{uid}r', '"_resume_version": "u'
        only_account = ai_keys.single_user_id() == uid
        for j in jobs:
            for c in PERSONAL_JOB_COLS:
                j[c] = None
            if j.get("status") in ("draft", "ready", "sent"):
                j["status"], j["applied_at"] = "found", None
            match = j.get("match_details_json")
            if match and mine not in match and not (only_account and anyones not in match):
                j["match_details_json"] = None
            d = drafts.get(j["id"])
            if d:
                j.update({c: d[c] for c in PERSONAL_JOB_COLS}, status=d["status"])
                j["applied_at"] = d["sent_at"].isoformat() if d["sent_at"] else None
        return jobs

    def _own_unsent_emails(self, user_id: int) -> list[dict]:
        conn = self._conn()
        try:
            with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
                cur.execute("SELECT j.* FROM job_drafts d JOIN jobs j ON j.id = d.job_id "
                            "WHERE d.user_id = %s AND d.status IN ('draft','ready') AND d.email_body IS NOT NULL "
                            "ORDER BY d.updated_at DESC", (user_id,))
                rows = [dict(r) for r in cur.fetchall()]
        except psycopg2.errors.UndefinedTable:
            conn.rollback()
            logger.warning("[db] job_drafts is missing: run db/migrations/031_per_user_data.sql")
            return []
        finally:
            self._put_conn(conn)
        return self.own_view([r for r in rows if not r.get("needs_review")])

    def get_unsent_emails(self) -> list[dict]:
        uid = _acting_user()
        if uid is not None:
            return self._own_unsent_emails(uid)
        conn = self._conn()
        try:
            with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
                cur.execute("""
                    SELECT * FROM jobs
                    WHERE status IN ('draft','ready')
                    AND email_body IS NOT NULL
                    AND COALESCE(needs_review, 0) = 0
                    ORDER BY scraped_at DESC
                """)
                return [dict(r) for r in cur.fetchall()]
        finally:
            self._put_conn(conn)

    def sent_count(self, conn=None) -> int:
        """Emails sent so far, by this account when signed in."""
        uid = _acting_user()
        conn, close = self._resolve_conn(conn)
        try:
            with conn.cursor() as cur:
                if uid is None:
                    cur.execute("SELECT COUNT(*) FROM jobs WHERE status = 'sent'")
                else:
                    cur.execute("SELECT COUNT(*) FROM job_drafts WHERE user_id = %s AND status = 'sent'", (uid,))
                return cur.fetchone()[0]
        except psycopg2.errors.UndefinedTable:
            conn.rollback()
            return 0
        finally:
            if close:
                self._put_conn(conn)

    def daily_sent_count(self) -> int:
        today = datetime.now().strftime("%Y-%m-%d")
        uid = _acting_user()
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                if uid is not None:
                    cur.execute("SELECT COUNT(*) FROM job_drafts WHERE user_id = %s AND sent_at >= %s", (uid, today))
                    return cur.fetchone()[0]
                cur.execute(
                    "SELECT COUNT(*) FROM jobs WHERE applied_at >= %s AND status='sent'",
                    (today,)
                )
                return cur.fetchone()[0]
        finally:
            self._put_conn(conn)

    # ── Run log ───────────────────────────────────────────────────────────────
    def start_run_log(self, run_id: str, triggered_by: str):
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO run_log (run_id, triggered_by, started_at, status)
                    VALUES (%s,%s,%s,%s)
                    ON CONFLICT (run_id) DO NOTHING
                """, (run_id, triggered_by, datetime.now().isoformat(), "running"))
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"[db] start_run_log failed: {e}")
        finally:
            self._put_conn(conn)

    def update_run_log(self, run_id: str, **kwargs):
        if not kwargs:
            return
        summary = kwargs.pop("summary", None)
        fields  = {k: v for k, v in kwargs.items()}
        if summary:
            fields["summary_json"] = json.dumps(summary)
        fields["finished_at"] = datetime.now().isoformat()

        set_clause = ", ".join(f"{k} = %s" for k in fields)
        values     = list(fields.values()) + [run_id]
        conn       = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(f"UPDATE run_log SET {set_clause} WHERE run_id = %s", values)
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"[db] update_run_log failed: {e}")
        finally:
            self._put_conn(conn)

    def get_run_log(self, run_id: str) -> dict | None:
        """One run_log row, read fresh (no cache): the saved outcome of a run."""
        conn = self._conn()
        try:
            with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
                cur.execute("SELECT * FROM run_log WHERE run_id = %s", (run_id,))
                row = cur.fetchone()
                return dict(row) if row else None
        finally:
            self._put_conn(conn)

    def get_recent_run_logs(self, limit: int = 20, conn=None) -> list[dict]:
        # Authoritative runtime is run_log (singular) — run_logs (plural) is legacy SQLite per db/schema.sql:53
        cached = self._disk_get("recent_run_logs", ttl=300) if limit <= 50 else None
        if cached is not None:
            return cached[:limit]
        conn, close = self._resolve_conn(conn)
        try:
            with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT * FROM run_log ORDER BY started_at DESC LIMIT %s", (limit,)
                )
                rows = [dict(r) for r in cur.fetchall()]
                if limit <= 50:
                    self._disk_set("recent_run_logs", rows, ttl=300)
                return rows
        finally:
            if close:
                self._put_conn(conn)

    # ── Job details ───────────────────────────────────────────────────────────
    def update_job_match(self, job_id: int, match_details_json: str, fit_score: int = None):
        self._disk_invalidate("all_jobs")
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                if fit_score is not None:
                    cur.execute(
                        "UPDATE jobs SET match_details_json = %s, fit_score = %s WHERE id = %s",
                        (match_details_json, fit_score, job_id)
                    )
                else:
                    cur.execute(
                        "UPDATE jobs SET match_details_json = %s WHERE id = %s",
                        (match_details_json, job_id)
                    )
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"[db] update_job_match failed: {e}")
        finally:
            self._put_conn(conn)

    def update_job_matches(self, rows) -> int:
        """Save many (job_id, match_details_json, fit_score) rows in one transaction.

        One round trip per 500 rows instead of two per row: on Neon each
        update_job_match costs ~0.75 s, so a feed of fresh jobs took minutes.
        A fit_score of None leaves the stored score as it is.
        """
        rows = [(int(j), md, fs) for j, md, fs in rows or []]
        if not rows:
            return 0
        self._disk_invalidate("all_jobs")
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                extras.execute_values(
                    cur,
                    "UPDATE jobs SET match_details_json = v.md, fit_score = COALESCE(v.fs, jobs.fit_score) "
                    "FROM (VALUES %s) AS v(id, md, fs) WHERE jobs.id = v.id",
                    rows, template="(%s::int, %s::text, %s::int)", page_size=500)
            conn.commit()
            return len(rows)
        except Exception as e:
            conn.rollback()
            logger.error(f"[db] update_job_matches failed: {e}")
            return 0
        finally:
            self._put_conn(conn)

    def get_job_by_id(self, job_id: int) -> dict | None:
        conn = self._conn()
        try:
            with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
                cur.execute("SELECT * FROM jobs WHERE id = %s", (job_id,))
                row = cur.fetchone()
                return self.own_view([dict(row)], conn)[0] if row else None
        finally:
            self._put_conn(conn)

    # ── Resume data ──────────────────────────────────────────────────────────
    # One global row from before accounts existed. It is nobody's resume to a
    # signed-in account, which gets its own active resume here instead.
    def save_resume_data(self, data: dict):
        if _acting_user() is not None:
            return
        self._cache_clear("resume_data")
        self._disk_invalidate("resume_data")
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("DELETE FROM resume_data")
                parsed = data.get("parsed_json") or data.get("parsed", {})
                skills = data.get("skills_json") or data.get("skills", [])
                roles = data.get("roles_json") or data.get("roles", [])
                health = data.get("health")
                cur.execute("""
                    INSERT INTO resume_data
                    (filename, file_size, uploaded_at, parsed_at, parse_status,
                     parsed_json, skills_json, roles_json, health_json)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                """, (
                    data.get("filename"),
                    data.get("file_size"),
                    data.get("uploaded_at"),
                    data.get("parsed_at"),
                    data.get("parse_status", "success"),
                    json.dumps(parsed) if isinstance(parsed, (dict, list)) else parsed,
                    json.dumps(skills) if isinstance(skills, (dict, list)) else skills,
                    json.dumps(roles) if isinstance(roles, (dict, list)) else roles,
                    json.dumps(health) if isinstance(health, (dict, list)) else health,
                ))
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"[db] save_resume_data failed: {e}")
        finally:
            self._put_conn(conn)

    def _resolve_conn(self, conn=None):
        """Return (connection, should_close). If conn is provided, don't close it."""
        if conn is not None:
            return conn, False
        return self._conn(), True

    def get_resume_data(self, conn=None) -> dict | None:
        uid = _acting_user()
        if uid is not None:
            from core.services.master_resume_service import get_master_resume_service
            rec = get_master_resume_service().get_active(user_id=uid)
            return {**rec, "parse_status": "success"} if rec and rec.get("parsed_json") else None
        cached = self._cache_get("resume_data")
        if cached is not None:
            return cached
        d = self._disk_get("resume_data", ttl=300)
        if d is not None:
            self._cache_set("resume_data", d)
            return d
        conn, close = self._resolve_conn(conn)
        try:
            with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT * FROM resume_data ORDER BY id DESC LIMIT 1"
                )
                row = cur.fetchone()
                if not row:
                    return None
                d = dict(row)
                for key in ("parsed_json", "skills_json", "roles_json", "health_json"):
                    if d.get(key):
                        try:
                            d[key] = json.loads(d[key])
                        except (json.JSONDecodeError, TypeError):
                            pass
                self._cache_set("resume_data", d)
                self._disk_set("resume_data", d, ttl=300)
                return d
        finally:
            if close:
                self._put_conn(conn)

    # ── Pipeline events ──────────────────────────────────────────────────────
    def save_pipeline_event(self, run_id: str, event: dict):
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                # pct is nullable for backward compat with old rows
                pct_val = event.get("pct")
                try:
                    pct_val = int(pct_val) if pct_val is not None else None
                except Exception:
                    pct_val = None
                cur.execute("""
                    INSERT INTO pipeline_events
                    (run_id, timestamp, agent, step, status, message, duration_ms, output_json, error, pct)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                """, (
                    run_id,
                    event.get("timestamp"),
                    event.get("agent"),
                    event.get("step"),
                    event.get("status", "running"),
                    event.get("message"),
                    event.get("duration_ms"),
                    json.dumps(event.get("output")) if event.get("output") else None,
                    event.get("error"),
                    pct_val,
                ))
            conn.commit()
        except Exception as e:
            # Fallback for deployments without pct column yet (pre-015)
            try:
                conn.rollback()
                with conn.cursor() as cur:
                    cur.execute("""
                        INSERT INTO pipeline_events
                        (run_id, timestamp, agent, step, status, message, duration_ms, output_json, error)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    """, (
                        run_id,
                        event.get("timestamp"),
                        event.get("agent"),
                        event.get("step"),
                        event.get("status", "running"),
                        event.get("message"),
                        event.get("duration_ms"),
                        json.dumps(event.get("output")) if event.get("output") else None,
                        event.get("error"),
                    ))
                conn.commit()
            except Exception as e2:
                conn.rollback()
                logger.error(f"[db] save_pipeline_event failed: {e2} (original {e})")
        finally:
            self._put_conn(conn)

    def get_pipeline_events(self, run_id: str) -> list[dict]:
        conn = self._conn()
        try:
            with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT * FROM pipeline_events WHERE run_id = %s ORDER BY id ASC",
                    (run_id,)
                )
                return [dict(r) for r in cur.fetchall()]
        finally:
            self._put_conn(conn)

    # ── Recruiters ───────────────────────────────────────────────────────────
    def save_recruiter(self, data: dict):
        self._disk_invalidate("all_recruiters")
        self._disk_invalidate("company_contacts")
        # Bug 3: normalize email + INSERT OR IGNORE (skip if it already exists).
        email = (data.get("email") or "").strip().lower() or None
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("""
                    INSERT INTO recruiters
                    (company, job_id, name, role, department, email, confidence, source, linkedin, contact_type, rank_score, discovered_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (email) DO NOTHING
                """, (
                    data.get("company"),
                    data.get("job_id"),
                    data.get("name"),
                    data.get("role"),
                    data.get("department"),
                    email,
                    data.get("confidence", 0),
                    data.get("source"),
                    data.get("linkedin"),
                    data.get("contact_type"),
                    data.get("rank_score", 0),
                    data.get("discovered_at", datetime.now().isoformat()),
                ))
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"[db] save_recruiter failed: {e}")
        finally:
            self._put_conn(conn)

    def get_all_recruiters(self, limit: int = 50, conn=None) -> list[dict]:
        cached = self._disk_get("all_recruiters", ttl=300) if limit <= 100 else None
        if cached is not None:
            return cached[:limit]
        conn, close = (conn, False) if conn is not None else (self._read_conn(), True)
        try:
            with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT * FROM recruiters ORDER BY coalesce(confidence, 0) DESC, discovered_at DESC LIMIT %s",
                    (limit,)
                )
                rows = [dict(r) for r in cur.fetchall()]
                if limit <= 100:
                    self._disk_set("all_recruiters", rows, ttl=300)
                return rows
        finally:
            if close:
                self._put_conn(conn)

    # ── Startups ────────────────────────────────────────────────────────────
    def save_startup_company(self, company: dict):
        self._disk_invalidate("startup_companies")
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM startup_companies WHERE lower(company) = lower(%s) AND coalesce(domain, '') = coalesce(%s, '')",
                    (company.get("company"), company.get("domain")),
                )
                cur.execute("""
                    INSERT INTO startup_companies
                    (company, domain, source, source_url, location, is_remote, job_count,
                     resume_match_score, role_match_score, tech_stack_match, experience_match,
                     remote_compatibility, overall_score, matched_roles, matched_skills, keywords,
                     summary, rank_reason, careers_page_url, discovered_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                """, (
                    company.get("company"),
                    company.get("domain"),
                    company.get("source"),
                    company.get("source_url"),
                    company.get("location"),
                    bool(company.get("is_remote", False)),
                    company.get("job_count", 0),
                    company.get("resume_match_score", 0),
                    company.get("role_match_score", 0),
                    company.get("tech_stack_match", 0),
                    company.get("experience_match", 0),
                    company.get("remote_compatibility", 0),
                    company.get("overall_score", 0),
                    json.dumps(company.get("matched_roles", [])),
                    json.dumps(company.get("matched_skills", [])),
                    json.dumps(company.get("keywords", [])),
                    company.get("summary"),
                    company.get("rank_reason"),
                    company.get("careers_page_url"),
                    company.get("discovered_at", datetime.now().isoformat()),
                ))
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"[db] save_startup_company failed: {e}")
        finally:
            self._put_conn(conn)

    def get_startup_companies(self, limit: int = 20, conn=None) -> list[dict]:
        cached = self._disk_get("startup_companies", ttl=300) if limit <= 200 else None
        if cached is not None:
            return cached[:limit]
        conn, close = self._resolve_conn(conn)
        try:
            with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT * FROM startup_companies ORDER BY overall_score DESC, discovered_at DESC LIMIT %s",
                    (limit,)
                )
                rows = [dict(r) for r in cur.fetchall()]
                for row in rows:
                    for key in ("matched_roles", "matched_skills", "keywords"):
                        if row.get(key):
                            try:
                                row[key] = json.loads(row[key])
                            except (json.JSONDecodeError, TypeError):
                                pass
                if limit <= 200:
                    self._disk_set("startup_companies", rows, ttl=300)
                return rows
        finally:
            if close:
                self._put_conn(conn)

    # ── Contacts ───────────────────────────────────────────────────────────
    def save_company_contact(self, contact: dict):
        self._disk_invalidate("all_recruiters")
        self._disk_invalidate("company_contacts")
        # Bug 3: normalize email; the unique index now backs this insert too.
        email = (contact.get("email") or "").strip().lower() or None
        conn = self._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    "DELETE FROM recruiters WHERE lower(company) = lower(%s) AND lower(coalesce(email, '')) = lower(%s) AND lower(coalesce(name, '')) = lower(%s)",
                    (contact.get("company"), contact.get("email", ""), contact.get("name", "")),
                )
                cur.execute("""
                    INSERT INTO recruiters
                    (company, name, role, department, email, confidence, source, linkedin, contact_type, rank_score, discovered_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    ON CONFLICT (email) DO NOTHING
                """, (
                    contact.get("company"),
                    contact.get("name"),
                    contact.get("role"),
                    contact.get("department"),
                    email,
                    contact.get("confidence", 0),
                    contact.get("source"),
                    contact.get("linkedin"),
                    contact.get("contact_type"),
                    contact.get("rank_score", 0),
                    contact.get("discovered_at", datetime.now().isoformat()),
                ))
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"[db] save_company_contact failed: {e}")
        finally:
            self._put_conn(conn)

    def get_company_contacts(self, company: str | None = None, limit: int = 50, conn=None) -> list[dict]:
        if company is None:
            cached = self._disk_get("company_contacts", ttl=300) if limit <= 100 else None
            if cached is not None:
                return cached[:limit]
        conn, close = self._resolve_conn(conn)
        try:
            with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
                if company:
                    cur.execute(
                        "SELECT * FROM recruiters WHERE lower(company) = lower(%s) ORDER BY coalesce(confidence, 0) DESC, discovered_at DESC LIMIT %s",
                        (company, limit),
                    )
                else:
                    cur.execute(
                        "SELECT * FROM recruiters ORDER BY coalesce(confidence, 0) DESC, discovered_at DESC LIMIT %s",
                        (limit,),
                    )
                rows = [dict(r) for r in cur.fetchall()]
                if company is None and limit <= 100:
                    self._disk_set("company_contacts", rows, ttl=300)
                return rows
        finally:
            if close:
                self._put_conn(conn)

    # ── Application tracker ─────────────────────────────────────────────────
    def upsert_application_tracker(self, application: dict):
        self._disk_invalidate("application_tracker")
        conn = self._conn()
        now = datetime.now().isoformat()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM application_tracker WHERE job_url = %s", (application.get("job_url"),))
                existing = cur.fetchone()
                if existing:
                    cur.execute("""
                        UPDATE application_tracker SET
                            company = %s,
                            role = %s,
                            source = %s,
                            date_applied = %s,
                            referral_contact = %s,
                            resume_version = %s,
                            cover_letter_version = %s,
                            email_status = %s,
                            application_status = %s,
                            follow_up_date = %s,
                            second_follow_up_date = %s,
                            notes = %s,
                            ats_before = %s,
                            ats_after = %s,
                            careers_page_url = %s,
                            linkedin_message = %s,
                            updated_at = %s
                        WHERE job_url = %s
                    """, (
                        application.get("company"),
                        application.get("role"),
                        application.get("source"),
                        application.get("date_applied"),
                        application.get("referral_contact"),
                        application.get("resume_version"),
                        application.get("cover_letter_version"),
                        application.get("email_status", "pending"),
                        application.get("application_status", "saved"),
                        application.get("follow_up_date"),
                        application.get("second_follow_up_date"),
                        application.get("notes"),
                        application.get("ats_before", 0),
                        application.get("ats_after", 0),
                        application.get("careers_page_url"),
                        application.get("linkedin_message"),
                        now,
                        application.get("job_url"),
                    ))
                else:
                    cur.execute("""
                        INSERT INTO application_tracker
                        (company, role, job_url, source, date_applied, referral_contact,
                         resume_version, cover_letter_version, email_status, application_status,
                         follow_up_date, second_follow_up_date, notes, ats_before, ats_after,
                         careers_page_url, linkedin_message, created_at, updated_at)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)
                    """, (
                        application.get("company"),
                        application.get("role"),
                        application.get("job_url"),
                        application.get("source"),
                        application.get("date_applied") or now,
                        application.get("referral_contact"),
                        application.get("resume_version"),
                        application.get("cover_letter_version"),
                        application.get("email_status", "pending"),
                        application.get("application_status", "saved"),
                        application.get("follow_up_date"),
                        application.get("second_follow_up_date"),
                        application.get("notes"),
                        application.get("ats_before", 0),
                        application.get("ats_after", 0),
                        application.get("careers_page_url"),
                        application.get("linkedin_message"),
                        now,
                        now,
                    ))
            conn.commit()
        except Exception as e:
            conn.rollback()
            logger.error(f"[db] upsert_application_tracker failed: {e}")
        finally:
            self._put_conn(conn)

    def get_application_tracker(self, limit: int = 100, conn=None) -> list[dict]:
        cached = self._disk_get("application_tracker", ttl=300) if limit <= 200 else None
        if cached is not None:
            return cached[:limit]
        conn, close = self._resolve_conn(conn)
        try:
            with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
                cur.execute(
                    "SELECT * FROM application_tracker ORDER BY coalesce(date_applied, created_at) DESC LIMIT %s",
                    (limit,)
                )
                rows = [dict(r) for r in cur.fetchall()]
                if limit <= 200:
                    self._disk_set("application_tracker", rows, ttl=300)
                return rows
        finally:
            if close:
                self._put_conn(conn)

    def get_followups_due(self) -> list[dict]:
        conn = self._conn()
        try:
            with conn.cursor(cursor_factory=extras.RealDictCursor) as cur:
                cur.execute("""
                    SELECT * FROM application_tracker
                    WHERE application_status IN ('applied', 'follow_up_due')
                      AND follow_up_date IS NOT NULL
                      AND follow_up_date <= %s
                    ORDER BY follow_up_date ASC
                """, (datetime.now().isoformat(),))
                return [dict(r) for r in cur.fetchall()]
        finally:
            self._put_conn(conn)


# ── Singleton ─────────────────────────────────────────────────────────────────
_db_instance = None


_db_instance_lock = threading.Lock()


def get_db() -> DBClient:
    """The process-wide client. Safe to call from several threads at once (the
    feed reads in parallel): only one of them builds the client."""
    global _db_instance
    if _db_instance is None:
        with _db_instance_lock:
            if _db_instance is None:
                _db_instance = DBClient()
    return _db_instance
