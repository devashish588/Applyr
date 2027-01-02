"""Undo, notes, interviews, follow-ups and sent emails: what a person does can be seen and taken back."""
from datetime import datetime, timedelta, timezone

import pytest

from core.services.application_service import get_application_service
from core.services.outcome_analytics_service import OutcomeAnalyticsService
from tests.test_first_group_fixes import contact  # noqa: F401
from tests.test_user_isolation import as_user, world  # noqa: F401


@pytest.fixture
def app(world, as_user):  # noqa: F811
    world.resume(world.alice)
    a, b = as_user(world.alice), as_user(world.bob)
    made = a.post("/api/applications", json={"job_id": world.job}).get_json()["application"]["id"]
    world.mine, world.theirs, world.app, world.url = a, b, made, f"/api/applications/{made}"
    yield world
    world.sql("DELETE FROM applications WHERE job_id = %s", (world.job,))


def _move(w, to, **more):
    return w.mine.post(f"{w.url}/move", json={"column": to, **more})


def _counts(w):
    return {k: v for k, v in OutcomeAnalyticsService().funnel(w.alice).items() if k in ("applications_submitted", "interview_count", "offer_count")}


def test_a_wrong_move_can_be_taken_back_and_counts_for_nothing(app):
    before = _counts(app)
    assert _move(app, "offer").status_code == 200 and _counts(app)["offer_count"] == before["offer_count"] + 1
    back = _move(app, "saved").get_json()["application"]
    assert back["current_state"] == "PREPARING" and back["submitted_at"] is None and _counts(app) == before


def test_undoing_a_move_back_keeps_the_day_it_was_applied_for(app):
    _move(app, "applied")
    app.sql("UPDATE applications SET submitted_at = '2026-12-20 10:00' WHERE id = %s", (app.app,))
    _move(app, "saved"), _move(app, "applied")
    assert app.sql("SELECT submitted_at::text FROM applications WHERE id = %s", (app.app,), fetch=True) == [("2026-12-20 10:00:00",)]


def test_a_closed_one_can_be_reopened(app):
    _move(app, "applied"), _move(app, "closed", outcome="REJECTED")
    assert app.mine.get(app.url).get_json()["application"]["outcome"] == "REJECTED"
    assert _move(app, "interview").status_code == 200
    now = app.mine.get(app.url).get_json()["application"]
    assert now["outcome"] == "NONE" and now["column"] == "interview" and now["submitted_at"]
    assert _move(app, "closed", outcome="WITHDRAWN").status_code == 200  # and closed again


def test_reopening_is_refused_when_the_job_was_saved_again(app):
    _move(app, "closed", outcome="WITHDRAWN")
    assert app.mine.post("/api/applications", json={"job_id": app.job}).status_code == 201
    assert "saved this job again" in _move(app, "saved").get_json()["error"]


def test_only_a_saved_job_can_be_removed_and_only_by_its_owner(app):
    assert app.theirs.delete(app.url).status_code == 404
    _move(app, "applied")
    assert app.mine.delete(app.url).status_code == 400
    _move(app, "saved")
    assert app.mine.delete(app.url).status_code == 200 and app.mine.get(app.url).status_code == 404
    assert app.mine.post("/api/applications", json={"job_id": app.job}).status_code == 201  # can be saved again


def test_i_have_applied_in_one_press(app):
    got = app.mine.post("/api/applications", json={"job_id": app.job, "applied": True}).get_json()["application"]
    assert got["id"] == app.app and got["current_state"] == "APPLIED"
    again = app.mine.post("/api/applications", json={"job_id": app.job, "applied": True}).get_json()["application"]
    assert again["id"] == app.app


def test_notes_deadline_and_pay_are_kept(app):
    put = lambda c, **d: c.put(f"{app.url}/details", json=d)
    assert put(app.mine, notes=" Ask Ravi ", deadline="2027-02-01", pay="6 LPA").status_code == 200
    got = put(app.mine, pay="7 LPA").get_json()["application"]
    assert (got["notes"], got["deadline"], got["pay"]) == ("Ask Ravi", "2027-02-01", "7 LPA")
    assert [c["deadline"] for c in app.mine.get("/api/applications/board").get_json()["columns"]["saved"] if c["id"] == app.app] == ["2027-02-01"]
    assert put(app.mine, deadline="soon").status_code == 400 and put(app.mine, notes="x" * 5001).status_code == 400
    assert put(app.theirs, notes="mine now").status_code == 404
    assert put(app.mine, deadline=None).get_json()["application"]["deadline"] is None


def _at(**away):
    return (datetime.now(timezone.utc) + timedelta(**away)).isoformat()


def test_adding_an_interview_moves_the_card_and_a_double_press_adds_one(app):
    when = _at(days=3)
    for _ in range(2):
        assert app.mine.post(f"{app.url}/interviews", json={"stage": "TECHNICAL", "scheduled_at": when}).status_code == 201
    got = app.mine.get(f"{app.url}/interviews").get_json()["interviews"]
    assert len(got) == 1 and app.mine.get(app.url).get_json()["application"]["column"] == "interview"
    card = [c for c in app.mine.get("/api/applications/board").get_json()["columns"]["interview"] if c["id"] == app.app][0]
    assert card["next_interview"] == when
    for off in (_at(days=-200), _at(days=900)):
        assert "Check the date" in app.mine.post(f"{app.url}/interviews", json={"stage": "FINAL", "scheduled_at": off}).get_json()["error"]


def test_cancelling_the_only_interview_puts_the_card_back(app):
    _move(app, "applied")
    iv = app.mine.post(f"{app.url}/interviews", json={"stage": "PANEL", "scheduled_at": _at(days=2)}).get_json()["interview"]["id"]
    assert app.mine.post(f"/api/interviews/{iv}/cancel").status_code == 200
    assert app.mine.get(app.url).get_json()["application"]["column"] == "applied" and _counts(app)["interview_count"] == 0


def test_a_follow_up_starts_with_words_and_is_kept_as_sent(app):
    _move(app, "applied")
    made = app.mine.post(f"{app.url}/follow-ups", json={"write": True}).get_json()["follow_up"]
    assert "I applied for the Python Developer role" in made["message_preview"] and made["status"] == "DRAFT"
    url = f"/api/follow-ups/{made['id']}"
    assert app.theirs.patch(url, json={"message": "x"}).status_code == 404
    assert app.mine.patch(url, json={"message": " ", "status": "SENT"}).status_code == 400
    sent = app.mine.patch(url, json={"message": "My words", "status": "SENT"}).get_json()["follow_up"]
    assert sent["status"] == "SENT" and sent["message_preview"] == "My words" and sent["sent_at"]
    assert app.mine.patch(url, json={"message": "later"}).status_code == 400
    assert "follow_up_sent" in [e["event_type"] for e in get_application_service().get_timeline(app.app, app.alice)]
    _move(app, "interview")
    assert app.mine.post(f"{app.url}/follow-ups", json={"write": True}).get_json()["follow_up"]["message_preview"].startswith("Hello,\n\nThank you for your time")
    app.mine.post(f"{app.url}/interviews", json={"stage": "TECHNICAL", "scheduled_at": _at(days=2)})  # not met yet
    assert "looking forward to our interview" in app.mine.post(f"{app.url}/follow-ups", json={"write": True}).get_json()["follow_up"]["message_preview"]


def test_sent_emails_can_be_read_again_even_when_the_contact_is_gone(contact, world, as_user):  # noqa: F811
    draft, b, email = contact
    d = draft().get_json()
    assert b.get("/api/sent-emails").get_json()["emails"] == []
    b.patch(f"/api/outreach/{d['outreach_id']}", json={"subject": "Hi", "body": "What I said"})
    b.patch(f"/api/outreach/{d['outreach_id']}", json={"state": "sent"})
    world.sql("DELETE FROM contacts WHERE user_id = %s", (world.bob,))
    got = b.get("/api/sent-emails").get_json()["emails"]
    assert [(m["to_email"], m["name"], m["company"], m["body"], m["state"]) for m in got] == [(email, "Priya Nair", "Acme", "What I said", "sent")]
    b.patch(f"/api/outreach/{d['outreach_id']}", json={"state": "replied"})
    assert b.get("/api/sent-emails").get_json()["emails"][0]["replied_at"]
    b.patch(f"/api/outreach/{d['outreach_id']}", json={"state": "sent"})
    assert b.get("/api/sent-emails").get_json()["emails"][0]["replied_at"] is None
    assert as_user(world.alice).get("/api/sent-emails").get_json()["emails"] == []


def test_jobs_you_hid_can_be_found_again(app):
    ids = lambda c: [j["id"] for j in c.get("/api/jobs?view=hidden&page=1").get_json()["jobs"]]
    app.mine.post(f"/api/jobs/{app.job}/hide")
    assert app.job in ids(app.mine) and app.job not in ids(app.theirs)
    assert app.mine.get("/api/jobs?page=1").get_json()["hidden_by_you"] >= 1
    app.mine.post(f"/api/jobs/{app.job}/unhide")
    assert app.job not in ids(app.mine)


def test_more_than_fifty_applications_are_all_listed(app):
    app.sql("INSERT INTO applications (job_id, attempt_number, current_state, user_id) SELECT %s, n, 'CLOSED', %s FROM generate_series(100, 160) n", (app.job, app.alice))
    assert len(app.mine.get("/api/applications").get_json()["applications"]) >= 62
