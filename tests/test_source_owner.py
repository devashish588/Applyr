"""Only the owner, the oldest account, may change the shared list of job sources."""
import uuid

import pytest

from tests.conftest import require_isolated_test_db

CHANGES = [("post", "/api/job-sources", {"url": "https://example.test/careers"}),
           ("put", "/api/job-sources/some-id", {"enabled": False}),
           ("delete", "/api/job-sources/some-id", None),
           ("post", "/api/job-sources/some-id/test", None)]


@pytest.fixture
def web(monkeypatch):
    from core.services import job_source_service
    db = require_isolated_test_db()
    import ui.app as webapp
    monkeypatch.setattr(webapp.limiter, "enabled", False)

    class Sources:  # records what got through; no real source is changed
        def __init__(self):
            self.calls = []

        def list_sources(self):
            return []

        def __getattr__(self, name):
            return lambda *a, **k: self.calls.append(name)

    sources = Sources()
    monkeypatch.setattr(job_source_service, "get_job_source_service", lambda: sources)

    def sql(q, args=(), fetch=False):
        conn = db._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(q, args)
                out = cur.fetchall() if fetch else None
            conn.commit()
            return out
        finally:
            db._put_conn(conn)

    tag = uuid.uuid4().hex[:8]
    # ids below every existing account, so "owner" is the oldest whatever else is in the database
    low = min(0, sql("SELECT COALESCE(MIN(id), 0) FROM users", fetch=True)[0][0])
    webapp.owner, webapp.other = low - 2, low - 1
    for uid in (webapp.owner, webapp.other):
        sql("INSERT INTO users (id, google_sub, email, name) VALUES (%s,%s,%s,'T')",
            (uid, f"{tag}{uid}", f"{tag}{uid}@example.test"))
    webapp.sources = sources
    yield webapp
    sql("DELETE FROM users WHERE google_sub LIKE %s", (f"{tag}%",))


def client(web, user_id=None):
    c = web.app.test_client()
    if user_id is not None:
        with c.session_transaction() as s:
            s["user_id"] = user_id
    return c


def send(c, change):
    method, path, body = change
    return getattr(c, method)(path, json=body).status_code


@pytest.mark.parametrize("change", CHANGES)
def test_another_account_is_refused(web, monkeypatch, change):
    monkeypatch.setattr(web, "REQUIRE_AUTH", True)
    assert send(client(web, web.other), change) == 403
    assert web.sources.calls == []


@pytest.mark.parametrize("change", CHANGES)
def test_the_owner_gets_through(web, monkeypatch, change):
    monkeypatch.setattr(web, "REQUIRE_AUTH", True)
    assert send(client(web, web.owner), change) not in (401, 403)
    assert web.sources.calls


@pytest.mark.parametrize("change", CHANGES)
def test_signed_out_is_refused(web, monkeypatch, change):
    monkeypatch.setattr(web, "REQUIRE_AUTH", True)
    assert send(client(web), change) == 401
    assert web.sources.calls == []


@pytest.mark.parametrize("change", CHANGES)
def test_a_local_install_without_sign_in_works_as_before(web, monkeypatch, change):
    monkeypatch.setattr(web, "REQUIRE_AUTH", False)
    assert send(client(web), change) not in (401, 403)
    assert web.sources.calls


def test_refused_when_the_owner_cannot_be_checked(web, monkeypatch):
    monkeypatch.setattr(web, "REQUIRE_AUTH", True)

    def down(*a, **k):
        raise RuntimeError("db down")
    c = client(web, web.owner)
    monkeypatch.setattr(web.auth_service, "db_conn", down)
    assert send(c, CHANGES[2]) == 403
    assert web.sources.calls == []


@pytest.mark.parametrize("who,can_edit", [("owner", True), ("other", False)])
def test_the_page_is_told_who_may_edit(web, monkeypatch, who, can_edit):
    monkeypatch.setattr(web, "REQUIRE_AUTH", True)
    assert client(web, getattr(web, who)).get("/api/job-sources").get_json()["can_edit"] is can_edit
