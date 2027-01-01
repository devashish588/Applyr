"""The library is shared; what a job is to one person is not (migration 037).

Found by using the app as two people: B's run replaced A's list with marketing jobs,
and B's "Hide job" hid it for A.
"""
import uuid

import pytest

import db.db_client as dbc
from core.ai import keys as ai_keys
from core.services import my_jobs, profile_store
from core.services.fit_rules import clear_context
from tests.conftest import require_isolated_test_db


@pytest.fixture
def two(monkeypatch):
    db = require_isolated_test_db()
    monkeypatch.setattr(dbc, "_db_instance", db)
    clear_context()
    tag = uuid.uuid4().hex[:8]

    class World:
        def sql(self, q, a=(), fetch=False):
            conn = db._conn()
            try:
                with conn.cursor() as cur:
                    cur.execute(q, a)
                    rows = cur.fetchall() if fetch else None
                conn.commit()
                return rows
            finally:
                db._put_conn(conn)

        def user(self, name, role, **prefs):
            uid = self.sql("INSERT INTO users (google_sub, email, name) VALUES (%s,%s,%s) RETURNING id",
                           (f"{name}{tag}", f"{name}{tag}@example.com", name), fetch=True)[0][0]
            profile_store.save(uid, {"personal": {"city": "Pune"}, "job_preferences": {"target_roles": [role], "experience_level": "entry", **prefs}})
            return uid

        def listed(self, uid, q=None):
            with ai_keys.acting_as(uid):
                return {j["title"] for j in db.get_jobs_page(q=q or tag)["jobs"]}

    w = World()
    w.db, w.tag = db, tag
    w.a, w.b = w.user("a", "AI Engineer"), w.user("b", "Marketing Manager", experience_level="senior")
    w.job = lambda title, **k: {"title": title, "company": f"Co{tag}{uuid.uuid4().hex[:4]}", "url": f"https://careers.acmelabs.co.in/{uuid.uuid4().hex}", "location": "Pune",
                                "source": "hirastra.com", "posted_at": "2026-12-31", "jd_text": tag, "description_snippet": tag, **k}
    yield w
    w.sql("DELETE FROM jobs WHERE company LIKE %s", (f"Co{tag}%",))
    w.sql("DELETE FROM users WHERE id = ANY(%s)", ([w.a, w.b],))
    clear_context()


def test_one_persons_run_leaves_the_others_list_alone(two):
    ai, ads = two.job("AI Engineer"), two.job("Marketing Manager")
    with ai_keys.acting_as(two.b):  # B's run finds both; only one is for B
        two.db.insert_jobs_batch([(ai, ["Not one of your target roles"])], status="skipped")
        two.db.insert_jobs_batch([(ads, [])], status="found")
        two.db.update_job_result(ads["url"], {"fit_score": 88}, status="skipped")
    assert two.listed(two.a) == {"AI Engineer"}
    assert two.listed(two.b) == {"Marketing Manager"}
    with ai_keys.acting_as(two.a):
        mine = two.db.get_jobs_page(q=two.tag)["jobs"][0]
        assert mine["fit_score"] is None and mine["status"] == "found"  # B's score and "skipped" are B's
        assert [j["url"] for j in two.db.unscored_jobs() if j["url"] in (ai["url"], ads["url"])] == [ai["url"]]
    shared = two.sql("SELECT fit_score, fit_flags, status FROM jobs WHERE url = ANY(%s)", ([ai["url"], ads["url"]],), fetch=True)
    assert shared == [(None, None, "found")] * 2


def test_hiding_a_job_hides_it_for_one_person(two):
    j = two.job("AI Engineer")
    with ai_keys.acting_as(two.b):
        two.db.insert_job(j)
        job_id = two.sql("SELECT id FROM jobs WHERE url = %s", (j["url"],), fetch=True)[0][0]
    with ai_keys.acting_as(two.a):
        assert two.db.set_job_hidden(job_id)["affected"] == 1
        assert two.db.set_job_hidden(job_id)["affected"] == 0
    assert two.listed(two.a) == set()
    with ai_keys.acting_as(two.b):
        assert two.db.get_job_by_id(job_id)["hidden_at"] is None
    with ai_keys.acting_as(two.a):
        assert two.db.set_job_hidden(job_id, False)["affected"] == 1
    assert two.listed(two.a) == {"AI Engineer"}


def test_a_changed_preference_applies_at_once(two):
    with ai_keys.acting_as(two.a):
        two.db.insert_jobs_batch([(two.job("AI Engineer"), []), (two.job("Accountant"), [])], status="found")
    assert two.listed(two.a) == {"AI Engineer"}
    profile_store.save(two.a, {"personal": {"city": "Pune"}, "job_preferences": {"target_roles": ["Accountant"], "experience_level": "entry"}})
    clear_context()
    assert two.listed(two.a) == {"Accountant"}


def test_a_library_too_big_to_check_at_once_is_checked_in_the_background(two, monkeypatch):
    with ai_keys.acting_as(two.b):
        two.db.insert_jobs_batch([(two.job("AI Engineer"), []) for _ in range(5)], status="found")
    monkeypatch.setattr(my_jobs, "INLINE", 2)
    monkeypatch.setattr(my_jobs, "CHUNK", 2)
    with ai_keys.acting_as(two.a):
        assert my_jobs.check() is True
        assert my_jobs.check(wait=True) is False
        assert two.db.get_jobs_page(q=two.tag)["filtered_total"] == 5


def test_text_decides_when_the_title_leaves_it_open(two):
    with ai_keys.acting_as(two.b):
        two.db.insert_jobs_batch([(two.job("AI Engineer", description_snippet=f"{two.tag} You must be authorized to work in the US", location="Remote"), [])])
    assert two.listed(two.a) == set()


def test_without_roles_nothing_is_called_a_fit(two):
    with ai_keys.acting_as(two.b):
        two.db.insert_job(two.job("AI Engineer"))
    profile_store.save(two.a, {"personal": {}, "job_preferences": {}})
    clear_context()
    assert two.listed(two.a) == set()


def test_matches_are_each_persons(two):
    j = two.job("AI Engineer")
    with ai_keys.acting_as(two.a):
        two.db.insert_job(j)
        job_id = two.sql("SELECT id FROM jobs WHERE url = %s", (j["url"],), fetch=True)[0][0]
        two.db.update_job_matches([(job_id, f'{{"final_score": 77, "_resume_version": "u{two.a}r1"}}', 77)])
        assert two.db.get_job_by_id(job_id)["fit_score"] == 77
        two.db.update_job_match(job_id, f'{{"final_score": 78, "_resume_version": "u{two.a}r1"}}')
        assert two.db.get_job_by_id(job_id)["fit_score"] == 77
    with ai_keys.acting_as(two.b):
        other = two.db.get_job_by_id(job_id)
        assert other["fit_score"] is None and other["match_details_json"] is None


def test_requests_arriving_together_read_the_columns_once_each(two, monkeypatch):
    from concurrent.futures import ThreadPoolExecutor
    monkeypatch.setattr(my_jobs, "_columns", ())
    with ThreadPoolExecutor(8) as pool:
        list(pool.map(lambda _: my_jobs.source(uid=two.a), range(16)))
    assert len(my_jobs._columns) == len(set(my_jobs._columns)) > 20
