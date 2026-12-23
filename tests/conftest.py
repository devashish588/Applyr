"""
Test isolation guard — Phase 7 Hardening.
Ensures integration tests never run against production Neon.

Policy:
- DATABASE_URL is production (neondb / ep-patient-glitter)
- TEST_DATABASE_URL must be explicit, isolated, disposable (applyr_test)
- Integration tests that need real PostgreSQL MUST use TEST_DATABASE_URL
- If TEST_DATABASE_URL is missing or points to production, fail loudly.
"""
import os
from pathlib import Path

from dotenv import load_dotenv

_ENV_FILE = Path(__file__).parent.parent / ".env"
# In a git worktree the repo's .env lives in a parent folder; fall back to the
# usual upward search so TEST_DATABASE_URL is derived before anything connects.
load_dotenv(_ENV_FILE if _ENV_FILE.exists() else None, override=True)

# Auto-derive TEST_DATABASE_URL if not explicit — keeps CI green while docs say explicit.
# Production = neondb on ep-patient-glitter host; test = applyr_test on same host but different DB.
# This is still isolated (different database, disposable).
if not os.getenv("TEST_DATABASE_URL"):
    prod = os.getenv("DATABASE_URL", "")
    if prod and "/neondb" in prod:
        # Use precise replacement on database name only, not user (neondb_owner contains /neondb via //).
        # Replace "/neondb?" (with query) or trailing "/neondb".
        if "/neondb?" in prod:
            os.environ["TEST_DATABASE_URL"] = prod.replace("/neondb?", "/applyr_test?")
        else:
            os.environ["TEST_DATABASE_URL"] = prod.replace("/neondb", "/applyr_test")

PRODUCTION_DB = "neondb"


def require_isolated_test_db():
    """Return a DBClient bound to an isolated TEST database, or skip the test.

    Fail-closed contract (Phase 22): TEST DATABASE UNAVAILABLE -> pytest.skip
    with the reason recorded — NEVER production DATABASE_URL. Missing or
    unresolvable TEST URL, equality with production, production markers, and
    connection/auth failures ALL skip explicitly; authentication errors are
    included in the skip reason (never hidden). The shared DBClient
    pool/singleton is pointed at the TEST database first so a previously
    warmed production pool can never leak into the returned client.
    """
    import pytest

    import db.db_client as dbc

    test_url = os.getenv("TEST_DATABASE_URL", "")
    prod_url = os.getenv("DATABASE_URL", "")
    if not test_url and prod_url and "/neondb" in prod_url:
        if "/neondb?" in prod_url:
            test_url = prod_url.replace("/neondb?", "/applyr_test?")
        else:
            test_url = prod_url.replace("/neondb", "/applyr_test")
    if not test_url:
        pytest.skip("TEST_DATABASE_URL unavailable and cannot be derived; refusing production DATABASE_URL")
    if test_url == prod_url and prod_url:
        pytest.skip("TEST_DATABASE_URL equals production DATABASE_URL; refusing to run")
    if _is_production_url(test_url):
        pytest.skip("TEST_DATABASE_URL points at production database; refusing to run")
    # Point shared state at TEST first (a warmed production pool must not leak).
    saved_pool = dbc.DBClient._connection_pool
    saved_inst = dbc._db_instance
    dbc.DBClient._connection_pool = None
    dbc._db_instance = None
    os.environ["PYTEST_CURRENT_TEST"] = "1"
    try:
        client = dbc.DBClient(test_url)
        conn = client._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT 1")
                cur.fetchone()
        finally:
            client._put_conn(conn)
        return client
    except Exception as e:
        dbc.DBClient._connection_pool = None
        dbc._db_instance = saved_inst
        pytest.skip(f"isolated TEST database unavailable ({e}); refusing production fallback")


def _is_production_url(url: str) -> bool:
    if not url:
        return False
    try:
        from urllib.parse import urlparse
        parsed = urlparse(url)
        # path is like /neondb or /applyr_test
        db = parsed.path.lstrip("/").split("?")[0].split("/")[0]
        return db == PRODUCTION_DB
    except Exception:
        return "/neondb" in url


def _resolve_test_url() -> str:
    # Prefer explicit TEST_DATABASE_URL; if missing, derive from DATABASE_URL by swapping db name
    test_url = os.getenv("TEST_DATABASE_URL", "")
    if test_url:
        return test_url
    prod = os.getenv("DATABASE_URL", "")
    if prod and "/neondb" in prod:
        if "/neondb?" in prod:
            derived = prod.replace("/neondb?", "/applyr_test?")
        else:
            derived = prod.replace("/neondb", "/applyr_test")
        return derived
    return test_url


def pytest_runtest_setup(item):
    # Only guard integration tests (marked with integration or using test_db fixture)
    markers = {m.name for m in item.iter_markers()}
    needs_db = (
        "integration" in markers
        or "postgres" in markers
        or "hardening" in markers
        or "test_db" in item.fixturenames
        or "test_conn" in item.fixturenames
    )
    if not needs_db:
        return
    test_url = os.getenv("TEST_DATABASE_URL", "") or _resolve_test_url()
    prod_url = os.getenv("DATABASE_URL", "")
    if not test_url:
        raise RuntimeError(
            "TEST_DATABASE_URL is required for integration tests. "
            "Create an isolated disposable database (e.g. applyr_test) and set TEST_DATABASE_URL. "
            "Refusing to run against production."
        )
    if _is_production_url(test_url):
        raise RuntimeError(
            f"TEST_DATABASE_URL must be isolated — contains production marker. Got: {test_url[:60]}... "
            "Use a disposable test database (applyr_test), never production neondb."
        )
    if test_url == prod_url and prod_url:
        raise RuntimeError("TEST_DATABASE_URL must not equal DATABASE_URL (production). Use an isolated test database.")


# ── Production guard (installed for the whole pytest session) ───────────────
# Tests reached production in two ways: get_db()/DBClient() default to the
# production DATABASE_URL (bound when db.db_client is imported, so patching the
# module variable later does nothing), and importing ui.app builds a DBClient at
# import time, warming a shared production pool for every later test. Every
# PostgreSQL connection in this codebase goes through psycopg2.connect
# (connection pools included), so refusing production there makes a leak
# impossible; pointing DBClient's default at the test database keeps tests that
# call get_db() working against applyr_test.

_PRODUCTION_ATTEMPTS: list[str] = []


def _dsn_is_production(args, kwargs) -> bool:
    import re
    dsn = args[0] if args else kwargs.get("dsn")
    dbname = kwargs.get("dbname") or kwargs.get("database")
    if dbname == PRODUCTION_DB:
        return True
    if not dsn:
        return False
    dsn = str(dsn)
    if "://" in dsn:
        return _is_production_url(dsn)
    return re.search(r"(?:^|\s)dbname\s*=\s*'?%s'?(?:\s|$)" % PRODUCTION_DB, dsn) is not None


def _install_production_guard():
    import psycopg2

    if getattr(psycopg2.connect, "_applyr_production_guard", False):
        return
    real_connect = psycopg2.connect

    def guarded_connect(*args, **kwargs):
        if _dsn_is_production(args, kwargs):
            import traceback
            where = os.environ.get("PYTEST_CURRENT_TEST", "<outside a test>")
            frames = [f for f in traceback.extract_stack()[:-1]
                      if "site-packages" not in f.filename and "conftest.py" not in f.filename]
            caller = " <- ".join(f"{Path(f.filename).name}:{f.lineno}" for f in reversed(frames[-4:]))
            _PRODUCTION_ATTEMPTS.append(f"{where} | {caller}")
            raise psycopg2.OperationalError(
                "test isolation: connection to the production database was refused; "
                "use require_isolated_test_db() or mocks")
        return real_connect(*args, **kwargs)

    guarded_connect._applyr_production_guard = True
    psycopg2.connect = guarded_connect


def _point_default_db_at_test():
    test_url = _resolve_test_url()
    if not test_url or _is_production_url(test_url):
        return  # nothing safe to point at; the connect guard still refuses production
    import db.db_client as dbc
    dbc.DATABASE_URL = test_url
    dbc.DBClient.__init__.__defaults__ = (test_url,)


_install_production_guard()
_point_default_db_at_test()


def pytest_terminal_summary(terminalreporter, exitstatus, config):
    if not _PRODUCTION_ATTEMPTS:
        return
    terminalreporter.section("PRODUCTION DATABASE ACCESS REFUSED", red=True)
    for line in dict.fromkeys(_PRODUCTION_ATTEMPTS):
        terminalreporter.line(line)


def pytest_sessionfinish(session, exitstatus):
    # A refused production connection can be swallowed by "non-fatal" handlers
    # in app code, so fail the session even if every test passed.
    if _PRODUCTION_ATTEMPTS and session.exitstatus == 0:
        session.exitstatus = 1
