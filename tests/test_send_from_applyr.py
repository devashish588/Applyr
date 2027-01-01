"""Contacts found after a run, LinkedIn links, and one-click sending from the person's own Gmail."""
import json
import uuid
from types import SimpleNamespace

import pytest

import db.db_client as dbc
from core.ai import keys as ai_keys
from core.services.contacts import auto, drafts, finder, linkedin, store
from core.services.gmail_service import GmailService
from tests.conftest import require_isolated_test_db


# ── LinkedIn ──────────────────────────────────────────────────────────────────
def _hit(title, slug="a", host="in.linkedin.com", path="in"):
    return {"title": title, "url": f"https://{host}/{path}/{slug}?trk=x"}


def test_only_people_whose_result_names_the_company_are_suggested():
    got = linkedin.read_results([
        _hit("Asha Rao - Talent Acquisition - Acme Robotics | LinkedIn", "asha"),
        _hit("Ravi Kumar – Founder at Acme Robotics | LinkedIn", "ravi"),
        _hit("Old Timer - Ex-Recruiter, Acme Robotics | LinkedIn", "old"),
        _hit("Someone Else - Recruiter - Other Ltd | LinkedIn", "else"),
        _hit("Acme Robotics is hiring | LinkedIn", "x", path="company"),
        _hit("Fake Site - Recruiter - Acme Robotics", "f", host="linkedin.com.evil.example")], "Acme Robotics Pvt Ltd")
    assert [(p["name"], p["url"]) for p in got] == [("Asha Rao", "https://www.linkedin.com/in/asha/"),
                                                    ("Ravi Kumar", "https://www.linkedin.com/in/ravi/")]


def test_the_contacts_own_profile_and_others_who_hire(monkeypatch):
    monkeypatch.setenv("TAVILY_API_KEY", "k")
    asked = []
    def post(url, json, timeout):
        asked.append(json["query"])
        hits = [_hit("Dev Shah - Engineer - Acme", "dev"), _hit("Asha Rao - Recruiter - Acme", "asha")] if "recruiter" in json["query"] \
            else [_hit("Jane Doe - CTO - Acme", "jane")]
        assert json["include_domains"] == ["linkedin.com"]
        return SimpleNamespace(status_code=200, json=lambda: {"results": hits})
    got = linkedin.find("Acme", "Jane Doe", post=post)
    assert got["contact"] == "https://www.linkedin.com/in/jane/" and len(asked) == 2
    assert [p["name"] for p in got["people"]] == ["Asha Rao"]  # an engineer doesn't hire
    monkeypatch.delenv("TAVILY_API_KEY")
    assert linkedin.find("Acme", "Jane Doe", post=post) == {"contact": None, "people": []}


def test_notes_fit_linkedins_limit_and_claim_nothing_false():
    n = linkedin.note("Priya Sharma", "Asha Rao", "AI Engineer (Remote, 0-2 yrs)", "Acme")
    assert n.startswith("Hello Asha, I'm Priya Sharma. I'm applying for AI Engineer at Acme.")
    assert len(linkedin.note("P" * 40, "Asha Rao", "Very Long Title " * 8, "Company " * 8)) <= linkedin.NOTE_LIMIT


def test_without_a_profile_the_link_is_a_search_and_says_so():
    r = linkedin.add_to({"job": {"company": "Acme", "title": "AI Engineer"}, "contact": {"name": "Jane Doe"}, "alternates": []},
                        "Priya", lookup=lambda c, n: {"contact": None, "people": []})
    assert r["contact"]["linkedin"]["is_profile"] is False and "/search/results/people/" in r["contact"]["linkedin"]["url"]


# ── the draft ─────────────────────────────────────────────────────────────────
def test_the_plain_draft_uses_the_resumes_own_words():
    facts = {"name": "Priya Sharma", "skills": ["Python"], "education": [{"end_year": "2026"}], "experience": [],
             "projects": [{"name": "DocSearch", "bullets": ["Built a search engine with LangChain"]}]}
    subject, body = drafts.template(facts, "Asha Rao", "AI Engineer", "Acme")
    assert subject == "AI Engineer application: Priya Sharma"
    assert "I'm Priya Sharma, a 2026 graduate. I'm applying for the AI Engineer role at Acme." in body
    assert "One of my projects is DocSearch: built a search engine with LangChain." in body
    assert "point me to them" in body and drafts.unsupported(body, facts, "AI Engineer at Acme") == []


# ── Gmail ─────────────────────────────────────────────────────────────────────
def test_gmail_connects_with_the_google_keys_sign_in_uses(monkeypatch, tmp_path):
    monkeypatch.setenv("GMAIL_CREDENTIALS_PATH", str(tmp_path / "none.json"))
    for k in ("GOOGLE_CLIENT_ID", "GOOGLE_CLIENT_SECRET"):
        monkeypatch.delenv(k, raising=False)
    assert GmailService().has_credentials_file is False
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "the-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "s")
    url, error = GmailService().get_auth_url("https://a.example/api/gmail/callback", user_id=1)
    assert error is None and "client_id=the-id" in url and "gmail.send" in url


def test_the_resume_is_attached(monkeypatch):
    import base64
    import email
    seen = {}
    class Api:
        def users(self): return self
        def messages(self): return self
        def send(self, userId, body):
            seen["m"] = email.message_from_bytes(base64.urlsafe_b64decode(body["raw"]))
            return SimpleNamespace(execute=lambda: {"id": "1"})
    g = GmailService()
    monkeypatch.setattr(g, "_ensure_service", lambda uid: Api())
    assert g.send_email(1, "a@acme.ai", "Hi", "Body", files=[('my "cv".pdf', b"%PDF-1")])["success"]
    part = [p for p in seen["m"].walk() if p.get_filename()][0]
    assert part.get_filename() == 'my "cv".pdf' and part.get_payload(decode=True) == b"%PDF-1"


# ── database ──────────────────────────────────────────────────────────────────
class FakeGmail:
    def __init__(self): self.sent, self.ready, self.answer = [], True, {"success": True}
    def is_ready(self, uid): return self.ready
    def send_email(self, uid, to, subject, body, files=None):
        self.sent.append((to, subject, body, files))
        return self.answer


@pytest.fixture
def world(monkeypatch, tmp_path):
    client = require_isolated_test_db()
    monkeypatch.setattr(dbc, "_db_instance", client)
    monkeypatch.setenv("MASTER_RESUME_DIR", str(tmp_path))
    import ui.app as webapp
    monkeypatch.setattr(webapp, "REQUIRE_AUTH", True)
    monkeypatch.setattr(webapp.limiter, "enabled", False)
    tag = uuid.uuid4().hex[:10]

    def sql(q, args=(), fetch=False):
        conn = client._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(q, args)
                rows = cur.fetchall() if fetch else None
            conn.commit()
            return rows
        finally:
            client._put_conn(conn)

    user = lambda n: sql("INSERT INTO users (google_sub, email, name) VALUES (%s,%s,%s) RETURNING id", (f"{n}{tag}", f"{n}{tag}@x.test", n), True)[0][0]
    me, other = user("me"), user("other")
    gmail = FakeGmail()
    monkeypatch.setattr("core.services.gmail_service.get_gmail_service", lambda: gmail)
    monkeypatch.setattr(linkedin, "find", lambda company, name="": {"contact": None, "people": []})

    def resume(uid, on_disk=False):
        rid = sql("INSERT INTO resumes (filename, stored_path, file_size, mime_type, status, active, uploaded_at, parsed_json, skills_json, roles_json, user_id) "
                  "VALUES ('cv.pdf','/gone/cv.pdf',5,'application/pdf','READY',TRUE,'2026-12-30T00:00:00',%s,'[]','[]',%s) RETURNING id",
                  (json.dumps({"name": "Priya Sharma", "skills": ["Python"]}), uid), True)[0][0]
        sql("INSERT INTO resume_files (resume_id, data) VALUES (%s,%s)", (rid, b"%PDF"))
        return rid

    def job(company, score=80, **extra):
        cols = {"title": "AI Engineer", "company": f"{company}{tag}", "url": f"https://x.example/{uuid.uuid4().hex}", "source": "test",
                "status": "found", "scraped_at": "2026-12-30T00:00:00", "real_score": 90, "fit_flags": "[]", "fit_score": score, **extra}
        own = {k: cols.pop(k) for k in ("fit_flags", "fit_score")}
        jid = sql(f"INSERT INTO jobs ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))}) RETURNING id", tuple(cols.values()), True)[0][0]
        sql("INSERT INTO user_jobs (user_id, job_id, fit_flags, fit_score) VALUES (%s,%s,%s,%s)", (me, jid, own["fit_flags"], own["fit_score"]))
        return jid

    def outreach(uid, status="published", job_id=None):
        addr = f"asha{uuid.uuid4().hex[:6]}@acme.test"
        sid = store.create_search(uid, job_id=job_id, company="Acme", title="AI Engineer")
        r = store.finish_search(sid, uid, {"job": {"job_id": job_id, "company": "Acme"}, "alternates": [],
                                          "contact": {"name": "Asha Rao", "role": "HR", "email": {"email": addr, "status": status}}})
        return store.create_outreach(uid, r["contact"]["id"], addr, "Subject", "Body", "first"), addr

    def act(uid):
        c = webapp.app.test_client()
        with c.session_transaction() as s:
            s["user_id"] = uid
        return c
    yield SimpleNamespace(sql=sql, me=me, other=other, gmail=gmail, resume=resume, job=job, outreach=outreach, act=act, tag=tag)
    sql("DELETE FROM jobs WHERE company LIKE %s", (f"%{tag}",))
    sql("DELETE FROM users WHERE id IN (%s,%s)", (me, other))


def test_send_goes_once_with_the_edited_text_and_the_resume(world):
    world.resume(world.me)
    oid, addr = world.outreach(world.me)
    c = world.act(world.me)
    r = c.post(f"/api/outreach/{oid}/send", json={"subject": "New\nsubject", "body": "New body"})
    assert r.status_code == 200 and r.get_json() == {"state": "sent", "to": addr, "attached": "cv.pdf"}
    assert world.gmail.sent == [(addr, "New subject", "New body", [("cv.pdf", b"%PDF")])]
    assert c.post(f"/api/outreach/{oid}/send", json={}).status_code == 409 and len(world.gmail.sent) == 1


@pytest.mark.parametrize("case,code", [("someone else's", 404), ("no gmail", 400), ("no resume", 400), ("unconfirmed", 400),
                                       ("reported", 400), ("daily limit", 429), ("opted out", 400)])
def test_what_is_never_sent(world, monkeypatch, case, code):
    if case != "no resume":
        world.resume(world.me)
    oid, addr = world.outreach(world.other if case == "someone else's" else world.me, "unconfirmed" if case == "unconfirmed" else "published")
    world.gmail.ready = case != "no gmail"
    if case == "reported":
        world.sql("UPDATE contacts SET reported = TRUE WHERE user_id = %s", (world.me,))
    if case == "daily limit":
        monkeypatch.setitem(store.LIMITS, "sends_per_day", 0)
    if case == "opted out":
        monkeypatch.setattr(store, "is_suppressed", lambda e: True)
    r = world.act(world.me).post(f"/api/outreach/{oid}/send", json={})
    assert r.status_code == code and world.gmail.sent == []


def test_a_refused_email_can_be_tried_again_but_an_unsure_one_cannot(world):
    world.resume(world.me)
    c = world.act(world.me)
    state = lambda oid: world.sql("SELECT state FROM outreach WHERE id = %s", (oid,), True)[0][0]
    oid, _ = world.outreach(world.me)
    world.gmail.answer = {"success": False, "error": "invalid_grant secret"}
    r = c.post(f"/api/outreach/{oid}/send", json={})
    assert r.status_code == 502 and "secret" not in r.get_json()["error"] and state(oid) == "draft"
    world.gmail.answer = {"success": False, "error": "timed out", "unsure": True}
    r = c.post(f"/api/outreach/{oid}/send", json={})
    assert r.status_code == 502 and "Sent folder" in r.get_json()["error"] and state(oid) == "sent"


def test_an_uploaded_resume_survives_the_disk_being_wiped(world, tmp_path):
    import io
    from unittest.mock import patch
    parsed = SimpleNamespace(model_dump=lambda: {"name": "P", "email": "p@x.test", "skills": ["Python"]})
    with patch("agents.resume_parser_agent.ResumeParserAgent") as agent:
        agent.return_value.parse_file.return_value = parsed
        rid = world.act(world.me).post("/api/resume", data={"file": (io.BytesIO(b"Me Test\nme@example.com\nSkills: Python"), "me.txt")}).get_json()["resume"]["id"]
    for f in tmp_path.iterdir():
        f.unlink()
    from core.services.master_resume_service import get_master_resume_service
    assert get_master_resume_service().active_file(world.me) == ("me.txt", b"Me Test\nme@example.com\nSkills: Python")
    assert world.act(world.me).get(f"/api/resume/file/{rid}").data == b"Me Test\nme@example.com\nSkills: Python"
    assert world.act(world.other).get(f"/api/resume/file/{rid}").status_code == 404


def _result(info, **k):
    return {"job": info.public(), "domain": "", "contact": {"name": "Asha Rao", "role": "HR", "score": 80, "email": None}, "alternates": [], "fallback": None}


def test_after_a_run_the_best_companies_are_looked_up_once(world, monkeypatch):
    world.resume(world.me)
    world.sql("UPDATE jobs SET hidden_at = NOW()::text WHERE fit_score >= 50 AND hidden_at IS NULL")  # other tests' jobs
    best, second = world.job("Best", 95), world.job("Second", 70)
    world.job("Best", 60); world.job("Weak", 30); world.job("Abroad", 90, fit_flags='["Outside India (X)"]'); world.job("Closed", 90, closed_at="2026-12-31")
    monkeypatch.setattr(finder, "run", _result)
    with ai_keys.acting_as(world.me):
        assert auto.after_run(world.me) == 2
        assert auto.after_run(world.me) == 0  # not again
    c = world.act(world.me)
    queue = c.get("/api/contact-queue").get_json()["searches"]
    assert [q["saved_job"]["id"] for q in queue] == [best, second]
    assert queue[0]["result"]["contact"]["linkedin"]["note"].startswith("Hello Asha, I'm Priya Sharma.")
    assert store.searches_today(world.me) == 0  # the person's own searches are untouched
    assert world.act(world.other).get("/api/contact-queue").get_json()["searches"] == []


def test_the_automatic_search_keeps_to_its_daily_limit_and_never_breaks_a_run(world, monkeypatch):
    world.resume(world.me)
    for n in ("A", "B", "C"):
        world.job(n, 90)
    monkeypatch.setattr(finder, "run", _result)
    monkeypatch.setattr(auto, "PER_DAY", 2)
    assert auto.after_run(world.me) == 2 and auto.after_run(world.me) == 0
    assert auto.after_run(None) == 0
    monkeypatch.setattr(auto, "PER_DAY", 50)
    monkeypatch.setattr(finder, "run", lambda *a, **k: 1 / 0)
    assert auto.after_run(world.me) == 0


def test_a_company_leaves_the_list_once_written_to(world):
    job = world.job("Acme")
    oid, _ = world.outreach(world.me, job_id=job)
    c = world.act(world.me)
    ids = lambda: [q["saved_job"]["id"] for q in c.get("/api/contact-queue").get_json()["searches"]]
    assert ids() == [job]
    world.resume(world.me)
    assert c.post(f"/api/outreach/{oid}/send", json={}).status_code == 200 and ids() == []
