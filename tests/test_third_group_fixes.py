"""Editing by hand, files to send, a forgotten password, and taking your data with you or deleting it."""
import io
import json
import time
import uuid
import zipfile

import fitz
import pytest
from docx import Document

import ui.app as app_module
from core.services import auth_service, documents, password_reset
from tests.test_user_isolation import as_user, world  # noqa: F401

RESUME = ("Priya Sharma\npriya@example.com | Pune\n\nSKILLS\nPython, efficient workflow\n\nEXPERIENCE\nML Intern, Acme Labs (2025)\n"
          "- Built files & <b>tools</b>\n- हिंदी ₹6 LPA\x07")


# ── files ─────────────────────────────────────────────────────────────────────
def test_a_pdf_holds_plain_readable_text():
    with fitz.open("pdf", documents.pdf(RESUME, "resume")) as doc:
        text = doc[0].get_text()
    assert "efficient workflow" in text and "Built files & <b>tools</b>" in text and "ML Intern, Acme Labs (2025)" in text and "₹6 LPA" in text
    with fitz.open("pdf", documents.pdf("A long letter with words. " * 700, "letter")) as doc:
        assert len(doc) > 1


def test_a_word_file_holds_the_same_text():
    lines = [p.text for p in Document(io.BytesIO(documents.docx(RESUME, "resume"))).paragraphs]
    assert lines == ["Priya Sharma", "priya@example.com | Pune", "SKILLS", "Python, efficient workflow", "EXPERIENCE", "ML Intern, Acme Labs (2025)",
                     "Built files & <b>tools</b>", "हिंदी ₹6 LPA"]


# ── editing by hand ───────────────────────────────────────────────────────────
@pytest.fixture
def studio(world, as_user):  # noqa: F811
    world.resume(world.alice)
    c, url = as_user(world.alice), f"/api/applications/studio/{world.job}"
    c.post(url, json={})
    return c, url, as_user(world.bob)


def test_an_edited_letter_is_kept_downloaded_and_not_doubted(studio):
    c, url, other = studio
    mine = "Dear team,\n\nI led the payments group at Flipkart for a while.\n\nAlice"
    assert c.put(f"{url}/letter", json={"text": mine}).status_code == 200
    now = c.get(url).get_json()["studio"]["cover_letter"]
    assert now["text"] == mine and now["status"] == "READY"  # their own words
    with fitz.open("pdf", c.get(f"{url}/letter.pdf").data) as doc:
        assert "Flipkart" in doc[0].get_text()
    assert c.get(f"{url}/letter.docx").headers["Content-Type"] == documents.MIME["docx"]
    assert other.get(f"{url}/letter.pdf").status_code == 404 and other.put(f"{url}/letter", json={"text": "x"}).status_code == 400
    assert c.put(f"{url}/letter", json={"text": "  "}).status_code == 400
    assert len(c.get(f"{url}/versions").get_json()["versions"]) == 2  # the first one can be brought back


def test_an_edited_resume_is_kept_and_can_be_put_back(studio):
    c, url, _ = studio
    first = c.get(url).get_json()["studio"]["tailored_resume"]["preview"]
    for text in ("My own resume", "My own resume, again"):
        assert c.put(f"{url}/resume", json={"text": text}).status_code == 200
    now = c.get(url).get_json()["studio"]["tailored_resume"]
    assert now["preview"] == "My own resume, again" and now["made_by"] == "you"
    c.put(f"{url}/resume", json={"text": None})
    back = c.get(url).get_json()["studio"]["tailored_resume"]
    assert back["preview"] == first and back["made_by"] != "you"


# ── a forgotten password ──────────────────────────────────────────────────────
@pytest.fixture
def person(world, monkeypatch):  # noqa: F811
    monkeypatch.setattr(app_module, "REQUIRE_AUTH", True)
    monkeypatch.setattr(app_module.limiter, "enabled", False)
    for k in ("RESEND_API_KEY", "FROM_EMAIL"):
        monkeypatch.delenv(k, raising=False)
    world.email = f"p{uuid.uuid4().hex[:8]}@gmail.com"
    world.uid = auth_service.register(world.email, "first password")
    yield world
    world.sql("DELETE FROM users WHERE id = %s", (world.uid,))


def _browser():
    return app_module.app.test_client()


def _sign_in(c, email, password):
    return c.post("/api/auth/email/login", json={"email": email, "password": password}).status_code


def test_the_owner_makes_a_link_that_works_once_and_signs_others_out(person, as_user, monkeypatch):  # noqa: F811
    old = _browser()
    assert _sign_in(old, person.email, "first password") == 200 and old.get("/api/applications").status_code == 200
    asked = [_browser().post("/api/auth/forgot", json={"email": e}).get_json() for e in (person.email, "nobody@gmail.com")]
    assert asked[0] == asked[1] == {"how": "owner"}  # doesn't tell who has an account
    monkeypatch.setattr(auth_service, "is_owner", lambda uid: uid == person.alice)
    owner, other = as_user(person.alice), as_user(person.bob)
    assert other.get("/api/password-requests").get_json()["requests"] == [] and other.post("/api/password-requests", json={"user_id": person.uid}).status_code == 403
    assert person.email in [r["email"] for r in owner.get("/api/password-requests").get_json()["requests"]]
    made = owner.post("/api/password-requests", json={"user_id": person.uid}).get_json()
    token = made["link"].split("/reset-password#")[1]
    assert made["email"] == person.email and person.sql("SELECT token_hash = %s FROM password_resets WHERE user_id = %s", (token, person.uid), fetch=True) == [(False,)]
    time.sleep(0.05)
    new = _browser()
    assert new.post("/api/auth/reset", json={"token": token, "password": "aaaaaaaaaa"}).status_code == 400  # and the link still works after
    assert new.post("/api/auth/reset", json={"token": token, "password": "second password"}).status_code == 200
    assert new.get("/api/applications").status_code == 200 and old.get("/api/applications").status_code == 401
    assert old.get("/api/auth/me").get_json()["authenticated"] is False
    assert _browser().post("/api/auth/reset", json={"token": token, "password": "third password"}).status_code == 400
    assert _sign_in(_browser(), person.email, "first password") == 400 and _sign_in(_browser(), person.email, "second password") == 200


def _from_google(c, monkeypatch, claims, reset=True):
    flow = type("F", (), {"oauth2session": type("O", (), {"_code_verifier": "v"})(), "credentials": type("C", (), {"id_token": "t"})(),
                          "fetch_token": lambda *a, **k: None, "authorization_url": lambda *a, **k: ("https://accounts.google.com/x", "st")})()
    monkeypatch.setattr(auth_service, "build_auth_flow", lambda state=None: flow)
    monkeypatch.setattr(auth_service, "verify_id_token", lambda _t: claims)
    c.get("/api/auth/login" + ("?reset=1" if reset else ""))
    return c.get("/api/auth/callback?state=st&code=x").headers["Location"]


def test_google_can_vouch_for_the_address(person, monkeypatch):
    c = _browser()
    assert c.post("/api/auth/reset", json={"password": "second password"}).status_code == 400
    assert _from_google(c, monkeypatch, {"sub": "g1", "email": person.email, "email_verified": True}).endswith("/reset-password")
    assert c.get("/api/auth/reset").get_json() == {"vouched": True}
    assert c.get("/api/applications").status_code == 401  # vouched for is not signed in
    assert c.post("/api/auth/reset", json={"password": "second password"}).status_code == 200
    assert _sign_in(_browser(), person.email, "second password") == 200


@pytest.mark.parametrize("claims, reason", [
    ({"email_verified": False}, "not_vouched"), ({"email": "nobody@gmail.com", "email_verified": True}, "no_password")])
def test_google_is_not_believed_about_everything(person, monkeypatch, claims, reason):
    c = _browser()
    assert f"signin={reason}" in _from_google(c, monkeypatch, {"sub": "g1", "email": person.email, **claims})
    assert c.get("/api/auth/reset").get_json() == {"vouched": False}


def test_only_mailboxes_google_runs_count():
    v = password_reset.google_vouches
    assert v({"email": "a@gmail.com", "email_verified": True}) and v({"email": "a@college.in", "hd": "college.in", "email_verified": True})
    assert not v({"email": "a@yahoo.com", "email_verified": True})


def test_an_ordinary_google_sign_in_still_cannot_open_a_password_account(person, monkeypatch):
    c = _browser()
    assert "signin=password" in _from_google(c, monkeypatch, {"sub": "g1", "email": person.email, "email_verified": True}, reset=False)
    assert c.get("/api/applications").status_code == 401


def test_changing_the_password_keeps_this_device_and_ends_the_others(person):
    here, there = _browser(), _browser()
    assert _sign_in(here, person.email, "first password") == _sign_in(there, person.email, "first password") == 200
    time.sleep(0.05)
    assert here.post("/api/user/password", json={"old": "wrong one", "new": "second password"}).status_code == 400
    assert here.post("/api/user/password", json={"old": "first password", "new": "second password"}).status_code == 200
    assert here.get("/api/applications").status_code == 200 and there.get("/api/applications").status_code == 401


@pytest.mark.parametrize("weak", ["aaaaaaaa", "        ", "abababab", "short"])
def test_passwords_anyone_would_guess_are_refused(weak):
    with pytest.raises(auth_service.SignInError):
        auth_service.new_hash(weak)


# ── your data ─────────────────────────────────────────────────────────────────
def test_everything_can_be_taken_along(world, as_user):  # noqa: F811
    world.resume(world.alice)
    world.sql("INSERT INTO resume_files (resume_id, data) SELECT id, 'the file' FROM resumes WHERE user_id = %s ON CONFLICT DO NOTHING", (world.alice,))
    got = as_user(world.alice).get("/api/user/export?file=1")
    with zipfile.ZipFile(io.BytesIO(got.data)) as z:
        data = json.loads(z.read("applyr-data.json"))
        assert data["user"]["id"] == world.alice and {"outreach", "contacts", "applications"} <= data.keys()
        assert any(n.startswith("resumes/") for n in z.namelist())
    assert "password_hash" not in got.data.decode("latin1") and "encrypted" not in json.dumps(data["user"])


def test_deleting_needs_the_address_and_leaves_nothing(person, tmp_path, monkeypatch):
    c = _browser()
    _sign_in(c, person.email, "first password")
    monkeypatch.setenv("UPLOAD_DIR", str(tmp_path))
    mine, theirs = tmp_path / "cv.pdf", tmp_path.parent / "outside.pdf"
    mine.write_text("x"), theirs.write_text("x")
    for p in (mine, theirs):
        person.sql("INSERT INTO resumes (filename, stored_path, file_size, mime_type, uploaded_at, status, active, user_id) VALUES ('cv.pdf', %s, 1, 'application/pdf', NOW()::text, 'READY', FALSE, %s)", (str(p), person.uid))
    assert c.delete("/api/user/account").status_code == 400 and c.delete("/api/user/account", json={"email": "x@y.in"}).status_code == 400
    assert c.delete("/api/user/account", json={"email": person.email.upper()}).status_code == 200
    assert person.sql("SELECT COUNT(*) FROM users WHERE id = %s", (person.uid,), fetch=True) == [(0,)]
    assert not mine.exists() and theirs.exists()  # only files in Applyr's own folders
    assert c.get("/api/applications").status_code == 401


def test_a_removed_resume_is_really_gone(world, as_user):  # noqa: F811
    world.resume(world.alice)
    from core.services.master_resume_service import get_master_resume_service
    rid = get_master_resume_service().get_active(world.alice)["id"]
    world.sql("INSERT INTO resume_files (resume_id, data) VALUES (%s, 'x') ON CONFLICT DO NOTHING", (rid,))
    get_master_resume_service().remove_active(world.alice)
    assert world.sql("SELECT r.parsed_json, f.resume_id FROM resumes r LEFT JOIN resume_files f ON f.resume_id = r.id WHERE r.id = %s", (rid,), fetch=True) == [(None, None)]
