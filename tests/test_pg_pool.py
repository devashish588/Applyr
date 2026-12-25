"""db.pg_pool: services reuse connections instead of a ~1.5 s connect per call.

Runs against the isolated test database only (applyr_test).
"""
import os

import psycopg2.extensions as ext
import pytest

from db import pg_pool


def _test_url():
    from tests.conftest import _is_production_url
    url = os.getenv("TEST_DATABASE_URL", "")
    if not url or _is_production_url(url):
        pytest.skip("isolated TEST_DATABASE_URL not available")
    return url


@pytest.fixture
def url():
    u = _test_url()
    pg_pool.close_all()
    try:
        c = pg_pool.connect(u)
        c.close()
    except Exception as e:
        pytest.skip(f"test database unavailable: {e}")
    yield u
    pg_pool.close_all()


def test_close_returns_the_connection_for_reuse(url):
    c1 = pg_pool.connect(url)
    c1.close()
    c2 = pg_pool.connect(url)
    try:
        assert c2 is c1
        assert not c2.closed
    finally:
        c2.close()


def test_open_transaction_is_rolled_back_when_returned(url):
    c = pg_pool.connect(url)
    with c.cursor() as cur:
        cur.execute("SELECT 1")
    assert c.info.transaction_status == ext.TRANSACTION_STATUS_INTRANS
    c.close()
    assert c.info.transaction_status == ext.TRANSACTION_STATUS_IDLE
    assert pg_pool.connect(url) is c


def test_autocommit_is_reset_when_returned(url):
    c = pg_pool.connect(url, autocommit=True)
    assert c.autocommit is True
    c.close()
    c2 = pg_pool.connect(url)
    assert c2 is c and c2.autocommit is False
    c2.close()


def test_each_database_url_has_its_own_pool(url):
    other = url + ("&" if "?" in url else "?") + "application_name=pg_pool_test"
    c1 = pg_pool.connect(url)
    c1.close()
    c2 = pg_pool.connect(other)
    try:
        assert c2 is not c1
    finally:
        c2.close()
    assert pg_pool.connect(url) is c1


def test_closing_twice_does_not_list_it_twice(url):
    c = pg_pool.connect(url)
    c.close()
    c.close()
    a = pg_pool.connect(url)
    b = pg_pool.connect(url)
    try:
        assert a is c and b is not c
    finally:
        a.close()
        b.close()


def test_a_closed_connection_is_never_reused(url):
    c = pg_pool.connect(url)
    c.discard()
    c.close()
    c2 = pg_pool.connect(url)
    try:
        assert c2 is not c and not c2.closed
    finally:
        c2.close()


def test_services_borrow_from_the_test_database_pool(url):
    from core.services import application_service, master_resume_service
    from core.services.auth_service import db_conn

    for conn in (application_service._conn(), master_resume_service._conn(autocommit=True)):
        try:
            assert conn._pool_url == url  # TEST_DATABASE_URL, never production
        finally:
            conn.close()
    with db_conn() as conn:
        assert conn._pool_url == url
