"""
Reusable psycopg2 connections for the services that open their own.

A fresh psycopg2.connect() to Neon costs about 1-1.5 s (TLS handshake), and
master_resume_service, application_service and auth_service.db_conn used to
open one per call. connect(url) hands back an idle connection to the same
database when there is one. Callers keep calling conn.close(): on these
connections that rolls back anything uncommitted and returns the connection
here instead of closing it.

Each database URL has its own idle list, so a process that resolves
TEST_DATABASE_URL never gets a connection to another database. New
connections still go through psycopg2.connect, so the test suite's
production guard sees every one of them.

autocommit=True is for reads: psycopg2 then sends no BEGIN before the first
query and the connection needs no ROLLBACK when returned, saving two round
trips (~250 ms each to Neon). Returned connections are reset to autocommit off.
"""

import threading
import time

import psycopg2
import psycopg2.extensions as _ext

_MAX_IDLE = 4          # idle connections kept per database URL
_PING_AFTER = 60.0     # seconds idle after which a connection is checked before reuse

_lock = threading.Lock()
_idle: dict[str, list] = {}


class PooledConnection(_ext.connection):
    """A psycopg2 connection whose close() returns it to the pool."""

    _pool_url = None
    _idle_since = 0.0
    _in_pool = False

    def close(self):
        if not _release(self):
            super().close()

    def discard(self):
        """Really close it (used for broken or surplus connections)."""
        super().close()


def connect(url: str, autocommit: bool = False):
    """Borrow a connection to `url`; close() gives it back."""
    while True:
        with _lock:
            stack = _idle.get(url)
            conn = stack.pop() if stack else None
        if conn is None:
            break
        if _usable(conn):
            conn._in_pool = False
            conn.autocommit = autocommit
            return conn
        conn.discard()
    conn = psycopg2.connect(url, connection_factory=PooledConnection)
    if isinstance(conn, PooledConnection):  # not when a test stubs psycopg2.connect
        conn._pool_url = url
    conn.autocommit = autocommit
    return conn


def _usable(conn) -> bool:
    if conn.closed:
        return False
    if time.monotonic() - conn._idle_since < _PING_AFTER:
        return True
    # Idle a while: Neon may have suspended the compute and dropped it.
    try:
        conn.autocommit = True
        with conn.cursor() as cur:
            cur.execute("SELECT 1")
        return True
    except Exception:
        return False


def _release(conn) -> bool:
    """Return conn to its pool. False means the caller should really close it."""
    url = conn._pool_url
    if conn._in_pool:
        return True  # closed twice: it is already back, never list it twice
    if url is None or conn.closed:
        return False
    try:
        status = conn.info.transaction_status
        if status in (_ext.TRANSACTION_STATUS_INTRANS, _ext.TRANSACTION_STATUS_INERROR):
            conn.rollback()  # same effect as closing with work uncommitted
        elif status != _ext.TRANSACTION_STATUS_IDLE:
            return False  # mid-query or connection lost
        conn.autocommit = False
    except Exception:
        return False
    with _lock:
        stack = _idle.setdefault(url, [])
        if len(stack) >= _MAX_IDLE:
            return False
        conn._idle_since = time.monotonic()
        conn._in_pool = True
        stack.append(conn)
    return True


def close_all() -> None:
    """Really close every idle connection (tests, shutdown)."""
    with _lock:
        conns = [c for stack in _idle.values() for c in stack]
        _idle.clear()
    for c in conns:
        try:
            c.discard()
        except Exception:
            pass
