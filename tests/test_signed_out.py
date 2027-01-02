"""
What a signed-out visitor gets from the server.

QA report 2026-12-30: 3.1/3.2 (no sign-in page) and 2.6 (a failed sign-in
showed raw JSON). The page needs to know whether this install asks for sign-in
at all, and a failed sign-in has to end up back in the app with a reason.
"""
import html
from unittest.mock import MagicMock

import pytest

APP = "https://applyr.example"


@pytest.fixture
def web(monkeypatch):
    import ui.app as webapp
    monkeypatch.setenv("FRONTEND_URL", APP)
    monkeypatch.setattr(webapp, "REQUIRE_AUTH", True)
    monkeypatch.setattr(webapp.limiter, "enabled", False)
    return webapp


def _visitor(web, state=None):
    c = web.app.test_client()
    if state:
        with c.session_transaction() as s:
            s["oauth_state"] = state
    return c


@pytest.mark.parametrize("required", [True, False])
def test_the_page_is_told_whether_sign_in_is_needed(web, monkeypatch, required):
    monkeypatch.setattr(web, "REQUIRE_AUTH", required)
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "id")
    monkeypatch.delenv("GOOGLE_CLIENT_SECRET", raising=False)
    assert _visitor(web).get("/api/auth/me").get_json() == {
        "authenticated": False, "login_required": required, "google": False}


def _reason(resp):
    assert resp.status_code == 302, resp.get_data(as_text=True)
    base, _, reason = resp.headers["Location"].partition("/?signin=")
    assert base == APP
    return reason


def test_cancelling_at_google_returns_to_the_app(web):
    assert _reason(_visitor(web, "s1").get("/api/auth/callback?state=s1&error=access_denied")) == "cancelled"


def test_an_old_sign_in_link_returns_to_the_app(web):
    assert _reason(_visitor(web).get("/api/auth/callback?state=old&code=x")) == "expired"


def test_google_refusing_the_code_returns_to_the_app(web, monkeypatch):
    flow = MagicMock()
    flow.fetch_token.side_effect = RuntimeError("invalid_grant secret-detail")
    monkeypatch.setattr(web.auth_service, "build_auth_flow", lambda **k: flow)
    resp = _visitor(web, "s1").get("/api/auth/callback?state=s1&code=x")
    assert _reason(resp) == "failed"
    assert "secret-detail" not in resp.headers["Location"]


def test_a_database_failure_while_signing_in_returns_to_the_app(web, monkeypatch):
    monkeypatch.setattr(web.auth_service, "build_auth_flow", lambda **k: MagicMock())
    monkeypatch.setattr(web.auth_service, "verify_id_token", lambda t: {"sub": "1"})
    monkeypatch.setattr(web.auth_service, "db_conn", MagicMock(side_effect=RuntimeError("db down")))
    client = _visitor(web, "s1")
    assert _reason(client.get("/api/auth/callback?state=s1&code=x")) == "failed"
    with client.session_transaction() as s:
        assert "user_id" not in s


def test_sign_in_that_is_not_set_up_returns_to_the_app(web, monkeypatch):
    monkeypatch.setattr(web.auth_service, "build_auth_flow", MagicMock(side_effect=EnvironmentError("GOOGLE_CLIENT_ID")))
    assert _reason(_visitor(web).get("/api/auth/login")) == "failed"


def test_too_many_sign_in_attempts_returns_to_the_app(web, monkeypatch):
    flow = MagicMock()
    flow.authorization_url.return_value = ("https://accounts.google.com/x", "s")
    flow.oauth2session._code_verifier = "v"
    monkeypatch.setattr(web.auth_service, "build_auth_flow", lambda **k: flow)
    monkeypatch.setattr(web.limiter, "enabled", True)
    web.limiter.reset()
    try:
        c = _visitor(web)
        assert {c.get("/api/auth/login").headers["Location"] for _ in range(200)} == {"https://accounts.google.com/x"}
        assert _reason(c.get("/api/auth/login")) == "busy"
    finally:
        web.limiter.reset()


@pytest.mark.parametrize("query, outcome", [
    ("?error=access_denied", None),
    ("", None),
    ("?code=x&state=s", (False, "<b>Traceback</b> secret-detail")),
    ("?code=x&state=s", (True, "Gmail connected as <b>a@b.c</b>")),
])
def test_connecting_gmail_always_ends_on_a_readable_page(web, monkeypatch, query, outcome):
    gmail = MagicMock()
    gmail.handle_callback.return_value = outcome
    monkeypatch.setattr(web, "get_gmail_service", lambda: gmail)
    c = _visitor(web)
    with c.session_transaction() as s:
        s["user_id"] = 1
    resp = c.get("/api/gmail/callback" + query)
    page = resp.get_data(as_text=True)
    assert resp.mimetype == "text/html"
    assert ("Gmail connected" if outcome and outcome[0] else "Gmail wasn't connected") in html.unescape(page)
    assert "secret-detail" not in page and "<b>" not in page
