"""Scheduled runs follow the account that asked and the owner chose, else the oldest with a resume."""
import pytest

from core.ai import keys as ai_keys
from core.services import auth_service, run_claim
from tests.test_user_isolation import as_user, world  # noqa: F401

URL = "/api/scheduled-account"


@pytest.fixture
def two(world, as_user, monkeypatch):  # noqa: F811
    """Alice owns the install, Bob came later. Other tests' accounts stay out of it."""
    world.resume(world.alice), world.resume(world.bob)
    world.sql("DELETE FROM scheduled_account")
    monkeypatch.setattr(auth_service, "is_owner", lambda uid: uid in (None, world.alice))
    ai_keys.clear_cache()
    world.default = ai_keys.owner_user_id()
    world.a, world.b = as_user(world.alice), as_user(world.bob)
    world.post = lambda c, **body: c.post(URL, json=body)
    yield world
    world.sql("DELETE FROM scheduled_account")


def test_it_takes_the_account_and_the_owner(two):
    assert two.default != two.bob
    assert two.post(two.a, action="choose", user_id=two.bob).status_code == 400  # Bob never asked
    assert two.b.get(URL).get_json()["account"] is None                           # whose it is stays private
    assert two.post(two.b, action="ask").get_json()["asked"] is True
    assert ai_keys.owner_user_id() == two.default                                 # asking changes nothing
    assert two.post(two.b, action="choose", user_id=two.bob).status_code == 403
    asked = two.a.get(URL).get_json()["requests"]
    assert [r["id"] for r in asked] == [two.bob] and asked[0]["has_resume"]
    assert two.b.get(URL).get_json()["requests"] == []
    assert two.post(two.a, action="choose", user_id=two.bob).status_code == 200
    assert ai_keys.owner_user_id() == two.bob
    now = two.b.get(URL).get_json()
    assert now["mine"] and now["chosen"] and now["account"]


@pytest.mark.parametrize("who, action", [("b", "withdraw"), ("a", "reset")])
def test_either_can_undo_it(two, who, action):
    two.post(two.b, action="ask"), two.post(two.a, action="choose", user_id=two.bob)
    assert two.post(getattr(two, who), action=action).status_code == 200
    assert ai_keys.owner_user_id() == two.default
    assert two.post(two.a, action="choose", user_id=two.bob).status_code == 400


def test_a_chosen_account_without_a_resume_is_passed_over(two):
    two.post(two.b, action="ask"), two.post(two.a, action="choose", user_id=two.bob)
    two.sql("UPDATE resumes SET active = FALSE WHERE user_id = %s", (two.bob,))
    assert ai_keys.owner_user_id() == two.default


def test_a_scheduled_run_belongs_to_the_account_it_works_for(two):
    from core.services.scheduler_service import SchedulerService
    two.post(two.b, action="ask"), two.post(two.a, action="choose", user_id=two.bob)
    two.sql("DELETE FROM run_log WHERE LOWER(status) = 'running'")
    try:
        assert SchedulerService()._acquire_run_lock("sa-run", "cron")
        assert two.sql("SELECT user_id FROM run_log WHERE run_id = 'sa-run'", fetch=True) == [(two.bob,)]
        assert two.b.get("/api/pipeline/progress").get_json()["run"]["scheduled"] is True
    finally:
        two.sql("DELETE FROM pipeline_events WHERE run_id = 'sa-run'"), two.sql("DELETE FROM run_log WHERE run_id = 'sa-run'")


def test_unknown_actions_are_refused(two):
    assert two.post(two.b, action="x").status_code == 400
    assert two.post(two.a, action="choose", user_id="1 OR 1=1").status_code == 400


def test_a_second_account_counts_at_once(two):
    import uuid
    two.sql("SELECT 1", fetch=True)
    ai_keys._CACHE["single"] = (float("inf"), two.alice)  # remembered from when there was one
    email = f"new{uuid.uuid4().hex[:8]}@example.com"
    uid = auth_service.register(email, "correct horse")
    try:
        assert ai_keys.single_user_id() is None
    finally:
        two.sql("DELETE FROM users WHERE id = %s", (uid,))
