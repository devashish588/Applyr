"""
The pytest session must never reach the production database (neondb).

tests/conftest.py refuses production at psycopg2.connect (pools included) and
points DBClient's default URL at the test database. These checks fail if
either guard is removed.
"""
import psycopg2
import pytest

from tests import conftest


def test_connect_to_production_is_refused():
    before = len(conftest._PRODUCTION_ATTEMPTS)
    with pytest.raises(psycopg2.OperationalError, match="production database was refused"):
        psycopg2.connect("postgresql://user:secret@127.0.0.1:1/neondb?sslmode=disable")
    with pytest.raises(psycopg2.OperationalError, match="production database was refused"):
        psycopg2.connect(dbname="neondb", host="127.0.0.1", port=1)
    # Undo the bookkeeping so these deliberate attempts don't fail the session.
    del conftest._PRODUCTION_ATTEMPTS[before:]


def test_pool_creation_for_production_is_refused():
    from psycopg2 import pool
    before = len(conftest._PRODUCTION_ATTEMPTS)
    with pytest.raises(psycopg2.OperationalError, match="production database was refused"):
        pool.ThreadedConnectionPool(1, 2, dsn="postgresql://user:secret@127.0.0.1:1/neondb")
    del conftest._PRODUCTION_ATTEMPTS[before:]


def test_dbclient_default_is_not_production():
    import db.db_client as dbc
    default_url = dbc.DBClient.__init__.__defaults__[0]
    assert default_url, "DBClient has no default URL during tests"
    assert not conftest._is_production_url(default_url)
    assert not conftest._is_production_url(dbc.DATABASE_URL)
