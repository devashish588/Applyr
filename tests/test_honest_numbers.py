"""The numbers on Today and Analytics must match what really happened.

Applications are moved through the real stage changes, so every expected number
below can be counted by hand.
"""
from datetime import datetime, timedelta, timezone

import pytest

from core.services.application_service import ApplicationService
from core.services.interview_store_service import InterviewStoreService
from core.services.outcome_analytics_service import OutcomeAnalyticsService
from tests.test_user_isolation import as_user, world  # noqa: F401  (fixtures)

APPS = ApplicationService()


def applied(world, uid, *states, outcome=None, days_ago=0, source="test"):
    """An application by uid, taken through `states` and optionally closed."""
    app_id = APPS.create_application(world.new_job(source=source), user_id=uid)["id"]
    when = (datetime.now(timezone.utc) - timedelta(days=days_ago)).isoformat()
    APPS.apply_application(app_id, submitted_at=when, user_id=uid)
    for state in states:
        APPS.patch_state(app_id, state, user_id=uid)
    if outcome:
        APPS.set_outcome(app_id, outcome, user_id=uid)
    return app_id


def funnel(uid):
    return OutcomeAnalyticsService().funnel(user_id=uid)


def test_eight_applications_two_interviews_is_a_quarter(world):
    for _ in range(6):
        applied(world, world.alice)
    for _ in range(2):
        applied(world, world.alice, "SCREENING", "INTERVIEW")
    f = funnel(world.alice)
    assert (f["applications_submitted"], f["interview_count"]) == (8, 2)
    assert f["application_to_interview_rate"] == 0.25


def test_a_plain_rejection_is_a_reply_but_not_a_screening(world):
    applied(world, world.alice, outcome="REJECTED")
    f = funnel(world.alice)
    assert (f["screening_count"], f["interview_count"], f["response_count"]) == (0, 0, 1)


@pytest.mark.parametrize("outcome", ["WITHDRAWN", "EXPIRED"])
def test_closing_without_hearing_back_is_not_a_reply(world, outcome):
    applied(world, world.alice, outcome=outcome)
    assert funnel(world.alice)["response_count"] == 0


def test_an_application_keeps_the_stages_it_reached_after_it_closes(world):
    applied(world, world.alice, "SCREENING", "INTERVIEW", "OFFER", outcome="ACCEPTED")
    applied(world, world.alice, "SCREENING", "INTERVIEW", "OFFER")
    applied(world, world.alice, "INTERVIEW", outcome="REJECTED")
    f = funnel(world.alice)
    assert (f["interview_count"], f["offer_count"], f["accepted_count"]) == (3, 2, 1)
    assert f["interview_to_offer_rate"] == pytest.approx(2 / 3, abs=0.001)
    assert f["offer_to_acceptance_rate"] == 0.5


def test_interview_records_and_interview_stages_both_count(world):
    booked = applied(world, world.alice)
    InterviewStoreService().create(booked, stage="TECHNICAL", user_id=world.alice)
    applied(world, world.alice, "INTERVIEW")
    assert funnel(world.alice)["interview_count"] == 2


def test_a_cancelled_interview_does_not_count(world):
    app_id = applied(world, world.alice)
    row = InterviewStoreService().create(app_id, stage="TECHNICAL", user_id=world.alice)
    InterviewStoreService().cancel(row["id"], user_id=world.alice)
    assert funnel(world.alice)["interview_count"] == 0


def test_source_rates_count_applications_not_interview_rounds(world):
    app_id = applied(world, world.alice, source="boardx")
    for stage in ("PHONE_SCREEN", "TECHNICAL"):
        InterviewStoreService().create(app_id, stage=stage, user_id=world.alice)
    applied(world, world.alice, "INTERVIEW", "OFFER", outcome="ACCEPTED", source="boardx")
    row = next(s for s in OutcomeAnalyticsService().source_performance(user_id=world.alice) if s["source"] == "boardx")
    assert (row["applications"], row["interviews"], row["offers"], row["interview_rate"]) == (2, 2, 1, 1.0)


def test_priority_rates_count_applications_not_interview_rounds(world):
    app_id = applied(world, world.alice)
    for stage in ("PHONE_SCREEN", "TECHNICAL"):
        InterviewStoreService().create(app_id, stage=stage, user_id=world.alice)
    tiers = OutcomeAnalyticsService().priority_insights(user_id=world.alice)["insights"]
    assert sum(t["interviews"] for t in tiers) == 1


# ── Weekly activity ───────────────────────────────────────────────────────────

def test_weekly_activity_uses_the_real_dates(world):
    applied(world, world.alice, days_ago=1)
    applied(world, world.alice, days_ago=2)
    applied(world, world.alice, "SCREENING", days_ago=10)
    applied(world, world.alice, days_ago=300)
    weeks = OutcomeAnalyticsService().weekly_activity(user_id=world.alice)
    assert len(weeks) == 8
    assert [w["applications"] for w in weeks] == [0, 0, 0, 0, 0, 0, 1, 2]
    assert [w["responses"] for w in weeks] == [0, 0, 0, 0, 0, 0, 0, 1], "the reply arrived today"
    assert weeks[-1]["to"] == datetime.now(timezone.utc).date().isoformat()


def test_weekly_activity_is_all_zero_when_nothing_happened(world):
    assert all(w["applications"] == w["responses"] == 0
               for w in OutcomeAnalyticsService().weekly_activity(user_id=world.alice))


# ── The Analytics page ────────────────────────────────────────────────────────

def analytics(client):
    r = client.get("/api/analytics")
    assert r.status_code == 200, r.get_data(as_text=True)
    return r.get_json()["analytics"]


def test_analytics_counts_the_accounts_own_applications(world, as_user):
    applied(world, world.alice, "SCREENING", "INTERVIEW", source="boardx")
    applied(world, world.alice, outcome="REJECTED", source="boardx")
    applied(world, world.alice, source="boardy")
    a = analytics(as_user(world.alice))
    assert (a["applications_submitted"], a["responses"], a["interviews"], a["offers"]) == (3, 2, 1, 0)
    assert a["applications_by_source"] == {"boardx": 2, "boardy": 1}
    assert a["company_response_rate"] == 66.7
    assert a["weekly_activity"][-1]["applications"] == 3
    b = analytics(as_user(world.bob))
    assert (b["applications_submitted"], b["responses"], b["interviews"], b["applications_by_source"]) == (0, 0, 0, {})


def test_the_shared_tracker_does_not_leak_into_anyones_numbers(world, as_user):
    world.sql("INSERT INTO application_tracker (company, role, application_status, source, created_at) "
              "VALUES (%s,'Dev','offer','elsewhere','2026-12-30')", (f"Co{world.tag}",))
    world.db._disk_invalidate("application_tracker")
    try:
        a = analytics(as_user(world.bob))
        assert (a["offers"], a["responses"], a["applications_by_source"]) == (0, 0, {})
    finally:
        world.sql("DELETE FROM application_tracker WHERE company=%s", (f"Co{world.tag}",))
        world.db._disk_invalidate("application_tracker")


def test_emails_drafted_counts_drafts_not_applications(world, as_user):
    world.draft(world.alice)
    applied(world, world.alice)
    a = analytics(as_user(world.alice))
    assert (a["emails_drafted"], a["emails_sent"], a["applications_submitted"]) == (1, 0, 1)


def test_analytics_has_no_made_up_figures(world, as_user):
    a = analytics(as_user(world.alice))
    assert "referral_success_rate" not in a and "average_time_to_first_response_days" not in a


# ── "Sent" means sent ─────────────────────────────────────────────────────────

def test_a_test_email_that_fails_says_why(world, as_user, monkeypatch):
    from email_module.sender import EmailSender
    monkeypatch.setattr(EmailSender, "send", lambda self, **k: False)
    r = as_user(world.alice).post("/api/email/test", json={"to": "someone@example.test"})
    body = r.get_json()
    assert body["success"] is False
    assert body["error"]


# ── Interview dates ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("when", ["next tuesday", "2026-13-45T10:00:00Z", 5])
def test_an_interview_needs_a_real_date(world, as_user, when):
    app_id = applied(world, world.alice)
    r = as_user(world.alice).post(f"/api/applications/{app_id}/interviews", json={"stage": "TECHNICAL", "scheduled_at": when})
    assert r.status_code == 400


def test_an_interview_can_be_added_before_the_date_is_known(world, as_user):
    app_id = applied(world, world.alice)
    r = as_user(world.alice).post(f"/api/applications/{app_id}/interviews", json={"stage": "PHONE_SCREEN"})
    assert r.status_code == 201 and r.get_json()["interview"]["scheduled_at"] is None
