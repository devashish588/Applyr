"""The first visit: create an account, start empty, add a resume, check the details it
filled in, and start a run that is not refused."""
import io
import os
import uuid
from datetime import datetime
from unittest.mock import patch

import psycopg2
import pytest

import db.db_client as dbc
from core.ai import keys as ai_keys
from core.services import onboarding
from tests.conftest import require_isolated_test_db

FRESHER = """Priya Sharma
priya.sharma@example.com | +91 98765 43210 | Pune, Maharashtra
linkedin.com/in/priyasharma | github.com/priyasharma

EDUCATION
B.Tech in Computer Science, College of Engineering Pune
2022 - 2026 | CGPA 8.1

PROJECTS
DocSearch
• Built a document search engine using Python, LangChain and ChromaDB

SKILLS
Python, JavaScript, React, FastAPI, LangChain, Machine Learning, SQL, Docker, Git
"""


@pytest.fixture
def web(monkeypatch, tmp_path):
    client = require_isolated_test_db()
    monkeypatch.setattr(dbc, "_db_instance", client)
    import ui.app as webapp
    monkeypatch.setattr(webapp, "REQUIRE_AUTH", True)
    monkeypatch.setattr(webapp.limiter, "enabled", False)
    monkeypatch.setenv("MASTER_RESUME_DIR", str(tmp_path))
    monkeypatch.setenv("RESUME_CACHE_DIR", str(tmp_path / "cache"))
    monkeypatch.setenv("PROFILE_PATH", str(tmp_path / "profile.json"))
    for k in ("GROQ_API_KEY", "OPENROUTER_API_KEY", "GEMINI_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    ai_keys.clear_cache()
    yield webapp
    conn = client._conn()
    with conn.cursor() as cur:
        cur.execute("DELETE FROM users WHERE email LIKE '%%@first-visit.test'")
    conn.commit()
    client._put_conn(conn)
    ai_keys.clear_cache()


def _email():
    return f"{uuid.uuid4().hex[:10]}@first-visit.test"


def _post(client, what, email, password="correct horse", **extra):
    return client.post(f"/api/auth/email/{what}", json={"email": email, "password": password, **extra})


def test_the_whole_first_visit(web):
    c = web.app.test_client()
    email = _email()
    assert _post(c, "register", email, name="Priya").status_code == 200
    me = c.get("/api/auth/me").get_json()
    assert me["authenticated"] and me["user"]["email"] == email and "password_hash" not in me["user"]

    start = c.get("/api/onboarding").get_json()
    assert start["step"] == "resume" and start["resume"] is None
    assert start["details"]["target_roles"] == [] and start["details"]["city"] == ""

    r = c.post("/api/resume", data={"file": (io.BytesIO(FRESHER.encode()), "priya.txt")})
    assert r.status_code == 200, r.get_json()
    read = c.get("/api/onboarding").get_json()
    d = read["details"]
    assert read["step"] == "details" and read["resume"]["skills"] >= 8 and read["resume"]["projects"] == 1
    assert d["name"] == "Priya Sharma" and "98765" in d["phone"] and d["city"] == "Pune"
    assert d["target_roles"][:2] == ["AI Engineer", "Machine Learning Engineer"] and "Software Engineer" in d["target_roles"]
    assert d["target_locations"] == ["Pune"] and d["experience_level"] == "entry" and d["fulltime_only"] is False

    c.put("/api/profile", json={"personal": {"city": "Pune", "phone": d["phone"]}, "target_roles": ["AI Engineer"],
                                "target_locations": ["Pune"], "experience_level": "entry"})
    done = c.get("/api/onboarding").get_json()
    assert done["step"] == "done" and done["details"]["target_roles"] == ["AI Engineer"]  # what was saved wins

    with patch("pipeline.orchestrator.JobApplicationAgent") as agent, patch("pipeline.orchestrator.EmailDraftingAgent"), \
            patch("pipeline.orchestrator.RecruiterDiscoveryAgent"), ai_keys.acting_as(me["user"]["id"]):
        agent.return_value.tailored_dir = agent.return_value.cover_letter_dir = os.environ["MASTER_RESUME_DIR"]
        from pipeline.orchestrator import Orchestrator
        run = Orchestrator(run_id="first")
    assert run.resume_blocked is False, run.resume_block_reason  # no work experience yet, only projects
    assert run.profile["job_preferences"]["target_roles"] == ["AI Engineer"]


def test_signing_in_again(web):
    email = _email()
    _post(web.app.test_client(), "register", email)
    c = web.app.test_client()
    assert _post(c, "login", email.upper()).status_code == 200
    assert c.get("/api/onboarding").status_code == 200


@pytest.mark.parametrize("email,password,says", [
    ("nope", "correct horse", "valid email"), ("a@first-visit.test", "short", "at least 8")])
def test_a_new_account_needs_an_email_and_a_password(web, email, password, says):
    r = _post(web.app.test_client(), "register", email, password)
    assert r.status_code == 400 and says in r.get_json()["error"]


def test_wrong_password_and_unknown_email_get_the_same_answer(web):
    email = _email()
    _post(web.app.test_client(), "register", email)
    c = web.app.test_client()
    wrong, unknown = _post(c, "login", email, "wrong password"), _post(c, "login", _email())
    assert wrong.status_code == unknown.status_code == 400 and wrong.get_json() == unknown.get_json()
    assert c.get("/api/auth/me").get_json()["authenticated"] is False


def test_an_email_gets_one_account(web):
    email = _email()
    _post(web.app.test_client(), "register", email)
    r = _post(web.app.test_client(), "register", email.upper(), "another password")
    assert r.status_code == 400 and "already has an account" in r.get_json()["error"]


def test_google_does_not_open_an_account_made_with_a_password(web, monkeypatch):
    from unittest.mock import MagicMock
    email = _email()
    _post(web.app.test_client(), "register", email)
    monkeypatch.setattr(web.auth_service, "build_auth_flow", lambda **k: MagicMock())
    monkeypatch.setattr(web.auth_service, "verify_id_token", lambda t: {"sub": "g-1", "email": email})
    c = web.app.test_client()
    with c.session_transaction() as s:
        s["oauth_state"] = "s1"
    assert c.get("/api/auth/callback?state=s1&code=x").headers["Location"].endswith("/?signin=password")
    assert c.get("/api/auth/me").get_json()["authenticated"] is False


def test_guessing_one_accounts_password_is_stopped(web, monkeypatch):
    monkeypatch.setattr(web.limiter, "enabled", True)
    web.limiter.reset()
    email, c = _email(), web.app.test_client()
    codes = [_post(c, "login", email, "guess number").status_code for _ in range(11)]
    assert codes == [400] * 10 + [429]
    assert _post(c, "login", _email(), "guess number").status_code == 400  # others can still sign in
    web.limiter.reset()


def test_a_forgotten_password_can_be_replaced(web):
    email = _email()
    _post(web.app.test_client(), "register", email)
    assert web.auth_service.set_password(email, "a new password")
    c = web.app.test_client()
    assert _post(c, "login", email).status_code == 400
    assert _post(c, "login", email, "a new password").status_code == 200
    assert web.auth_service.set_password(_email(), "a new password") is False


@pytest.mark.parametrize("jobs,level", [
    ([], "entry"),
    ([("Software Intern", "2020-01", "2026-01")], "entry"),
    ([("Developer", "2023-01", "")], "mid"),
    ([("Developer", "2015", "2020"), ("Lead", "2020-01", "2026-01")], "senior"),
    ([("Developer", "", "")], "entry")])
def test_level_comes_from_dated_jobs(jobs, level):
    parsed = {"experience": [{"title": t, "start_iso": a, "end_iso": b} for t, a, b in jobs]}
    assert onboarding.suggested_level(parsed, datetime(2026, 12, 31)) == level


def test_a_new_database_is_set_up_and_one_in_use_is_left_alone():
    url = os.getenv("TEST_DATABASE_URL", "")
    require_isolated_test_db()
    from scripts.migrate import migrate
    assert migrate(url, new_only=True) == {"new": False, "applied": []}
    name = f"fresh_{uuid.uuid4().hex[:8]}"
    admin = psycopg2.connect(url)
    admin.autocommit = True
    pool, inst = dbc.DBClient._connection_pool, dbc._db_instance
    try:
        admin.cursor().execute(f"CREATE DATABASE {name}")
        fresh = url.rsplit("/", 1)[0] + "/" + name
        dbc.DBClient._connection_pool = None
        first = migrate(fresh, new_only=True)
        assert first["new"] and "033_email_sign_in.sql" in first["applied"]
        assert migrate(fresh) == {"new": False, "applied": []}
        if dbc.DBClient._connection_pool is not None:
            dbc.DBClient._connection_pool.closeall()
    finally:
        dbc.DBClient._connection_pool, dbc._db_instance = pool, inst
        admin.cursor().execute(f"DROP DATABASE IF EXISTS {name} WITH (FORCE)")
        admin.close()
