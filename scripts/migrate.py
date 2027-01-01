"""Set up or update the database: runs db/migrations/*.sql that it has not run yet.

    python scripts/migrate.py              update this database
    python scripts/migrate.py --new-only   set up a new database, leave an existing one alone

The container runs --new-only at every start, so a new install needs no manual
step, while a database already in use only changes when its owner runs this (or
the "Update database" workflow on GitHub). Uses DATABASE_URL.
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import psycopg2  # noqa: E402

_LOCK_KEY = 45


def _exists(cur, table: str) -> bool:
    cur.execute("SELECT to_regclass(%s) IS NOT NULL", (table,))
    return cur.fetchone()[0]


def migrate(url: str, new_only: bool = False) -> dict:
    """{"new": was the database empty, "applied": [file names]}"""
    files = sorted((ROOT / "db" / "migrations").glob("*.sql"))
    conn = psycopg2.connect(url)
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            new = not _exists(cur, "jobs")
        if new_only and not new:
            return {"new": False, "applied": []}
        if new:
            # The base tables (jobs, run_log, ...) come from the app's first connection.
            from db.db_client import DBClient
            DBClient(url)
        conn.autocommit = False
        with conn.cursor() as cur:
            cur.execute("SELECT pg_advisory_xact_lock(%s)", (_LOCK_KEY,))
            cur.execute("CREATE TABLE IF NOT EXISTS schema_migrations "
                        "(name TEXT PRIMARY KEY, applied_at TIMESTAMPTZ NOT NULL DEFAULT NOW())")
            cur.execute("SELECT name FROM schema_migrations")
            done = {r[0] for r in cur.fetchall()}
            applied = []
            for f in files:
                if f.name in done:
                    continue
                cur.execute(f.read_text(encoding="utf-8"))  # safe to repeat, so an older database just catches up
                cur.execute("INSERT INTO schema_migrations (name) VALUES (%s)", (f.name,))
                applied.append(f.name)
        conn.commit()  # all or nothing
        return {"new": new, "applied": applied}
    finally:
        conn.close()


def main() -> int:
    import db.db_client  # noqa: F401  loads .env, as the web app does
    import os
    url = os.getenv("DATABASE_URL", "")
    if not url:
        print("DATABASE_URL is not set.")
        return 1
    try:
        result = migrate(url, new_only="--new-only" in sys.argv[1:])
    except psycopg2.Error as e:
        print(f"Database update failed, nothing was changed: {type(e).__name__}")
        return 1
    print(f"Applied {len(result['applied'])} update(s)." if result["applied"] else "Nothing to update.")
    if result["new"]:
        from scripts.seed_ats_job_sources import main as add_sources
        add_sources()
    return 0


if __name__ == "__main__":
    sys.exit(main())
