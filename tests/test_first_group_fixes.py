"""What one person does stays theirs, drafts are kept, and AI text says nothing the resume doesn't."""
import uuid
from unittest.mock import patch

import pytest

from core.services import application_writer as w, my_jobs
from core.services.contacts import drafts, fact_check, store
from core.services.hiring_posts import judge, own_site
from tests.test_user_isolation import as_user, world  # noqa: F401

ME = {"name": "Priya Sharma", "skills": ["Python", "React"], "education": [{"degree": "B.Tech", "institution": "COEP Pune"}],
      "experience": [{"title": "ML Intern", "company": "Acme Labs", "bullets": ["Built a search service with Python for 20 users"]}]}


# ── pasted posts ──────────────────────────────────────────────────────────────
@pytest.fixture
def paste(world, as_user):  # noqa: F811
    world.resume(world.alice), world.resume(world.bob)
    world.a, world.b = as_user(world.alice), as_user(world.bob)
    made = []

    def go(client, link=None, company="Google"):
        text = f"Company: {company}\nRole: Software Engineer {uuid.uuid4().hex[:6]}\nApply: hr@some-site.in, 9876543210"
        with patch("core.services.hiring_posts.judge", lambda p, link=None: judge(p, link=link, resolves=lambda _d: True)):
            got = client.post("/api/jobs/paste-post", json={"text": text, "link": link}).get_json()
        made.append(got["job_id"])
        return got
    yield lambda *a, **k: (world, go(*a, **k))
    world.sql("DELETE FROM applications WHERE job_id = ANY(%s)", (made,))
    world.sql("DELETE FROM jobs WHERE id = ANY(%s)", (made,))


def test_a_pasted_post_is_seen_only_by_whoever_pasted_it(paste, world, as_user):  # noqa: F811
    _, got = paste(as_user(world.bob))
    job = got["job_id"]
    assert world.b.get(f"/api/jobs/{job}").status_code == 200
    assert world.a.get(f"/api/jobs/{job}").status_code == 404
    assert world.a.post("/api/applications", json={"job_id": job}).status_code in (400, 404)
    assert world.sql(f"SELECT 1 FROM {my_jobs.source('j', world.alice)} WHERE id = {job}", fetch=True) == []
    assert world.sql(f"SELECT 1 FROM {my_jobs.source('j', world.bob)} WHERE id = {job}", fetch=True) == [(1,)]


def test_it_cannot_touch_or_hide_a_shared_job(paste, world, as_user):  # noqa: F811
    url = f"https://careers.shared{uuid.uuid4().hex[:6]}.in/1"
    world.sql("INSERT INTO jobs (title, company, url, source, scraped_at, jd_text) VALUES ('Engineer', 'Shared', %s, 't', NOW()::text, 'the real text')", (url,))
    _, got = paste(as_user(world.bob), link=url)
    assert world.sql("SELECT jd_text, private_to, is_duplicate_of FROM jobs WHERE url = %s", (url,), fetch=True) == [("the real text", None, None)]
    mine = world.sql("SELECT url, private_to, canonical_id FROM jobs WHERE id = %s", (got["job_id"],), fetch=True)[0]
    assert mine[0].startswith(url + "#") and mine[1] == world.bob and mine[2].startswith("private-")
    world.sql("DELETE FROM jobs WHERE url = %s", (url,))


def test_two_people_can_paste_the_same_post(world, as_user):  # noqa: F811
    from core.services.hiring_posts import post_url
    assert post_url("x" * 40, None, 1) != post_url("x" * 40, None, 2)


def test_a_site_that_is_not_the_companys_is_pointed_out(paste, world, as_user):  # noqa: F811
    _, got = paste(as_user(world.bob))
    assert "doesn't look like Google's own site" in got["reasons"][0] and got["real_score"] <= 55


@pytest.mark.parametrize("company, site, same", [
    ("Google", "careers.google.com", True), ("Tata Consultancy Services", "tcs.com", True), ("Acme Soft Pvt Ltd", "acmesoft.in", True),
    ("HCL Technologies", "hcltech.com", True), ("Google", "some-site.in", False), ("Google", "goo.in", False)])
def test_which_sites_are_a_companys_own(company, site, same):
    assert own_site(company, [site]) is same


def test_nobody_can_rename_a_company_for_everyone(world, as_user):  # noqa: F811
    assert as_user(world.bob).post(f"/api/jobs/{world.job}/company", json={"company": "Renamed"}).status_code in (404, 405)


# ── drafts to people ──────────────────────────────────────────────────────────
@pytest.fixture
def contact(world, as_user):  # noqa: F811
    world.resume(world.bob)
    sid = store.create_search(world.bob, title="AI Engineer", company="Acme")
    email = f"p{uuid.uuid4().hex[:8]}@acme.in"
    cid = world.sql("INSERT INTO contacts (user_id, search_id, name, role) VALUES (%s, %s, 'Priya Nair', 'Recruiter') RETURNING id", (world.bob, sid), fetch=True)[0][0]
    world.sql("INSERT INTO contact_emails (contact_id, email, status) VALUES (%s, %s, 'published')", (cid, email))
    b = as_user(world.bob)
    yield lambda **body: b.post(f"/api/contacts/{cid}/draft", json=body), b, email
    world.sql("DELETE FROM outreach WHERE user_id = %s", (world.bob,))
    world.sql("DELETE FROM contact_searches WHERE id = %s", (sid,))


def test_looking_at_a_draft_again_shows_the_same_one_with_its_edits(contact):
    draft, b, _ = contact
    first = draft().get_json()
    assert first["kind"] == "first"
    b.patch(f"/api/outreach/{first['outreach_id']}", json={"subject": "Mine", "body": "My own words"})
    for _ in range(4):
        again = draft()
        assert again.status_code == 201 and (again.get_json()["outreach_id"], again.get_json()["body"]) == (first["outreach_id"], "My own words")
    fresh = draft(again=True).get_json()
    assert fresh["outreach_id"] != first["outreach_id"] and fresh["body"] != "My own words" and fresh["kind"] == "first"


def test_only_emails_that_went_out_count(contact):
    draft, b, _ = contact
    for kind in ("first", "follow_up"):
        d = draft().get_json()
        assert d["kind"] == kind
        b.patch(f"/api/outreach/{d['outreach_id']}", json={"state": "sent"})
        late = b.patch(f"/api/outreach/{d['outreach_id']}", json={"body": "changed afterwards"}).get_json()
        assert late["body"] != "changed afterwards"  # what was sent stays as sent
    assert draft().status_code == 429


# ── leaving someone out ───────────────────────────────────────────────────────
def test_opting_out_needs_no_account_and_works_without_a_mail_key(world, contact, monkeypatch):  # noqa: F811
    import ui.app as app_module
    draft, _, email = contact
    monkeypatch.setattr(app_module, "REQUIRE_AUTH", True)
    monkeypatch.setattr("email_module.sender.EmailSender.send", lambda *a, **k: False)
    out = app_module.app.test_client().post("/api/opt-outs", json={"email": email})
    try:
        assert out.status_code == 200 and "Done" in out.get_json()["message"]
        assert store.is_suppressed(email) and draft().status_code == 400
        assert app_module._asked_not_to_be_written_to(email)
    finally:
        world.sql("DELETE FROM email_suppressions WHERE email_hash = %s", (store.email_hash(email),))


# ── the resume as edited ──────────────────────────────────────────────────────
def test_what_was_edited_is_what_gets_written():
    row = {"name": "TaskBoard", "bullets": ["Old words"], "description": "• New words\n• And more", "tech_stack": ["Rust"], "technologies": ["Go"]}
    text = w.resume_text({"name": "P", "projects": [row], "experience": [{"title": "Dev", "duration": "2020", "start_date": "Jan 2021", "end_date": "Present",
                          "bullets": ["Old job"], "description": "New job"}], "education": [{"degree": "B.Tech", "duration": "2019 – 2023", "start_year": "2020", "end_year": "2024"}]})
    assert "- New words\n- And more" in text and "Old" not in text and "(Rust)" in text and "(Jan 2021 – Present)" in text and "(2020 – 2024)" in text
    assert "New words" in drafts._proof({"projects": [row]}) or "new words" in drafts._proof({"projects": [row]})


def test_saving_an_edit_updates_the_bullets_too(world, as_user):  # noqa: F811
    from core.services.master_resume_service import MasterResumeService
    _, _, out = MasterResumeService._validate_parsed_update({"projects": [{"name": "A", "bullets": ["old"], "description": ""}]})
    assert out["projects"][0]["bullets"] == []


# ── facts ─────────────────────────────────────────────────────────────────────
JOB = "We need Kubernetes and Salesforce. 7 years of experience. Pune."


@pytest.mark.parametrize("lie, word", [
    ("I led the payments team at Flipkart.", "Flipkart"), ("I hold a PhD from IIT Bombay.", "PhD"), ("I am certified in Salesforce.", "Salesforce"),
    ("I bring deep Kubernetes experience to your team.", "kubernetes"), ("I have seven years of experience in Python.", "seven years"),
    ("I have 7 years of experience.", "7"), ("I won a national award for my work.", "won"), ("I managed a group of interns.", "managed"),
    ("My service was used by 200 users.", "200")])
def test_a_made_up_claim_is_caught(lie, word):
    assert word in drafts.unsupported(lie, {"resume": w.resume_text(ME)}, JOB, ("AI Engineer", "Globex"))
    with patch.object(w, "_ask", return_value=f"Dear Globex hiring team,\n\n{lie} " + "I built a search service with Python at Acme Labs. " * 4):
        assert w.letter(ME, "AI Engineer", "Globex", JOB)[1] == w.REJECTED


def test_a_true_letter_passes():
    letter = ("Dear Hiring Manager,\n\nI am applying for the AI Engineer role at Globex in Pune. As an ML Intern at Acme Labs, I built a search service with "
              "Python for 20 users.\n\nYour post asks for Kubernetes, which I want to learn. I studied for a B.Tech at COEP Pune, and I've used React too.\n\n"
              "I'd welcome a chance to talk. Thank you for your time.\n\nSincerely,\nPriya Sharma")
    assert drafts.unsupported(letter, {"resume": w.resume_text(ME)}, JOB, ("AI Engineer", "Globex")) == []
    with patch.object(w, "_ask", return_value=letter):
        assert w.letter(ME, "AI Engineer", "Globex", JOB) == (letter, w.MADE_BY_AI)


@pytest.mark.parametrize("bad", ['{"message": "unterminated letter ' + "word " * 40, "", "Sure.", "```\n" + "word " * 50, "word " * 900])
def test_broken_answers_are_not_letters(bad):
    assert not fact_check.is_a_letter(bad)


def test_a_change_that_adds_a_lie_is_marked_and_stays_marked(world, as_user):  # noqa: F811
    world.resume(world.alice)
    c, url = as_user(world.alice), f"/api/applications/studio/{world.job}"
    c.post(url, json={})

    def say(text, ask="make it stronger"):
        gateway = type("G", (), {"generate": lambda *_: type("R", (), {"text": text})})()
        with patch("core.ai.gateway.get_ai_gateway", return_value=gateway):
            return c.post(f"{url}/chat", json={"message": ask})
    got = say("Dear team, I led the payments group at Flipkart and would like to talk.").get_json()
    assert got["status"] == "REQUIRES_REVIEW" and "Flipkart" in got["doubts"]
    later = c.get(url).get_json()["studio"]["cover_letter"]
    assert later["status"] == "REQUIRES_REVIEW" and "Flipkart" in later["doubts"]
    assert say('{"message": "half a').status_code == 400
    told = say("Dear team, I led the payments group at Flipkart and would like to talk.", "say that I led the payments group at Flipkart").get_json()
    assert told["status"] == "READY"  # their own word for it


def test_two_tabs_cannot_send_the_same_draft_twice(world, as_user, monkeypatch):  # noqa: F811
    import threading
    import time
    world.resume(world.bob)
    world.sql("UPDATE jobs SET hr_email = 'hr@acme.in' WHERE id = %s", (world.job,))
    went = []

    def send(self, **mail):
        went.append(mail["to"])
        time.sleep(0.3)
        return True
    monkeypatch.setattr("email_module.sender.EmailSender.send", send)
    monkeypatch.setattr("email_module.sender.EmailSender.gmail_ready", lambda *_: True)
    monkeypatch.setattr("core.services.master_resume_service.MasterResumeService.active_file", lambda *_: ("r.pdf", b"x"))
    press = lambda c: c.post("/api/emails/send", json={"items": [{"id": world.job, "subject": "Hi", "body": "Hello"}]})
    tabs = [threading.Thread(target=press, args=(as_user(world.bob),)) for _ in range(2)]
    [t.start() for t in tabs], [t.join() for t in tabs]
    assert press(as_user(world.bob)).get_json()["failed"][0]["reason"] == "Already sent"
    assert went == ["hr@acme.in"]
