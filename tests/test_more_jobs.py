"""More of the right jobs: Hirastra's lists, wider board searches, scoring that doesn't
stop at ten matches, and the "Almost fits" list."""
import json
import uuid
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

import db.db_client as dbc
from core.services import hirastra_feed as hf
from core.services.fit_rules import check
from tests.conftest import require_isolated_test_db

PROFILE = {"personal": {"city": "Pune"}, "job_preferences": {
    "target_roles": ["AI Engineer", "Software Engineer"], "target_locations": ["Pune"], "experience_level": "entry"}}
TODAY = datetime.now().date().isoformat()


def _row(title="AI Engineer", company="Acme", url="https://acme.example/jobs/1", place="Pune", exp="Freshers (0–1 yrs)",
         added=TODAY, est=True):
    guess = '<abbr class="row__est">Est.</abbr> ' if est else ""
    return (f'<li class="row"><p class="row__company">{company}</p><h2 class="row__role"><a href="/jobs/x">{title}</a></h2>'
            f'<ul class="row__skills"><li>Python</li><li>RAG</li></ul><p class="row__place"><span class="sr-only">Location: </span>{place}</p>'
            f'<p class="row__exp"><span class="sr-only">Experience: </span><span class="tag">Freshers welcome</span>{exp}</p>'
            f'<p class="row__pay">{guess}<span class="row__pay-value">₹8–14 LPA</span></p>'
            f'<p class="row__added"><time datetime="{added}">x</time></p>'
            f'<a class="btn btn--apply" href="{url}">Apply<span class="sr-only"> for it</span></a></li>')


def _get(pages):
    def get(url):
        return pages.get(url.rsplit("/", 1)[1], (200, "", None))
    return get


def test_a_row_becomes_a_job_that_links_to_the_employer():
    job = hf.parse_list("<ul>" + _row())[0]
    assert (job["title"], job["company"], job["location"]) == ("AI Engineer", "Acme", "Pune, India")
    assert job["url"] == "https://acme.example/jobs/1" and job["posted_at"] == TODAY
    assert "Python, RAG" in job["jd_text"] and "estimate by Hirastra" in job["jd_text"]
    assert "estimate" not in hf.parse_list(_row(est=False))[0]["jd_text"]


@pytest.mark.parametrize("exp,flags", [
    ("Freshers (0–1 yrs)", []), ("1–3 yrs exp", []), ("Students & freshers", []),
    ("2+ yrs exp", ["Asks for 2+ years"]), ("2–4 yrs exp", ["Asks for 2+ years"])])
def test_the_stated_experience_reaches_the_fit_rules(exp, flags):
    assert check(hf.parse_list(_row(exp=exp))[0], PROFILE) == flags


def test_a_run_keeps_recent_matching_jobs_once_each():
    old = (datetime.now() - timedelta(days=60)).date().isoformat()
    page = _row() + _row("Sales Manager", url="https://acme.example/2") + _row(url="https://acme.example/3", added=old)
    jobs, cat, _, seen = hf.fetch_jobs(None, PROFILE, _get({"ai-ml-jobs": (200, page, None), "developer-jobs": (200, _row(), None),
                                                          "internships": (200, _row("AI Intern", url="https://acme.example/4"), None)}))
    assert cat == "SUCCESS" and seen == 4
    assert sorted((j["url"][-1], j["type"]) for j in jobs) == [("1", ""), ("4", "internship")]


def test_full_time_only_skips_internships():
    profile = {**PROFILE, "job_preferences": {**PROFILE["job_preferences"], "fulltime_only": True}}
    asked = []
    def get(url):
        asked.append(url)
        return 200, _row() + _row("AI Engineer Intern", url="https://acme.example/5"), None
    jobs, *_ = hf.fetch_jobs(None, profile, get)
    assert [j["url"][-1] for j in jobs] == ["1"] and not any("internships" in u for u in asked)


def test_failures_are_reported_and_one_bad_page_does_not_lose_the_rest():
    assert hf.fetch_jobs(None, PROFILE, lambda u: (403, "", "BLOCKED"))[1] == "BLOCKED"
    assert hf.fetch_jobs(None, PROFILE, lambda u: (200, "<html>new design</html>", None))[1] == "SCHEMA_CHANGED"
    get = _get({"ai-ml-jobs": (200, _row(), None), "developer-jobs": (0, "", "TIMEOUT")})
    assert hf.fetch_jobs(None, PROFILE, get)[1] == "SUCCESS"


def test_hirastra_is_read_directly_by_policy():
    from core.services.job_source_adapters import _mode_to_adapter
    from core.services.job_source_service import _classify_url, _policy_for_host
    assert _classify_url("https://hirastra.com/jobs") == ("hirastra", "HirastraAdapter")
    assert _policy_for_host("hirastra.com", "hirastra") == ("FEED", "HIRASTRA", True, False)
    assert _mode_to_adapter("HIRASTRA") == "HirastraAdapter"


def test_boards_are_searched_near_the_user_and_across_india(monkeypatch):
    from core.services import jobspy_source as js
    for k in ("JOBSPY_LOCATION", "JOBSPY_COUNTRY"):
        monkeypatch.delenv(k, raising=False)
    asked = []
    js.fetch_jobs(SimpleNamespace(host="in.indeed.com"), PROFILE, scrape=lambda **k: asked.append((k["location"], k["country_indeed"])) or [])
    assert set(asked) == {("Pune", "india"), ("India", "india")} and asked[0][0] == "Pune"
    assert js.search_places({"personal": {"city": "Austin"}}) == ["Austin"]


@pytest.mark.parametrize("profile,resume", [
    ({"personal": {"city": "Jabalpur"}}, None),  # was searched for in the USA
    ({"personal": {"city": "Satna"}}, {"parsed_json": {"phone": "+91 98765 43210"}}),
    ({}, {"parsed_json": {"location": "Pune, India"}})])
def test_any_indian_town_is_searched_in_india(monkeypatch, profile, resume):
    from core.services import jobspy_source as js
    for k in ("JOBSPY_LOCATION", "JOBSPY_COUNTRY"):
        monkeypatch.delenv(k, raising=False)
    asked = []
    js.fetch_jobs(SimpleNamespace(host="in.indeed.com"), profile, resume, scrape=lambda **k: asked.append((k["location"], k["country_indeed"])) or [])
    assert {c for _, c in asked} == {"india"} and "India" in {p for p, _ in asked}


def test_a_board_that_refuses_is_not_asked_again_and_again(monkeypatch):
    from core.services import jobspy_source as js
    asked = []
    def refuse(**k):
        asked.append(1)
        raise RuntimeError("403 blocked")
    assert js.fetch_jobs(SimpleNamespace(host="www.naukri.com"), PROFILE, scrape=refuse)[1] == "BLOCKED"
    assert len(asked) == 2


def test_scoring_goes_on_after_the_email_limit(monkeypatch):
    from pipeline.orchestrator import Orchestrator
    run = Orchestrator.__new__(Orchestrator)
    run.event_callback, run.parsed_resume, run.profile, run.user_id, run.dry_run, run.auto_apply = None, {}, PROFILE, None, True, False
    run.results = {k: 0 for k in ("good_matches", "applications_drafted", "emails_drafted", "jobs_applied", "skipped", "basic_scored")}
    run.results.update(applications=[], errors=[])
    saved = []
    run._save_to_db = lambda job, result, email=None, status="found": saved.append((status, result["fit_score"], bool(email)))
    run.job_agent = SimpleNamespace(process=lambda *a: {"should_apply": True, "fit_score": 80, "materials": {}})
    run.recruiter_agent = SimpleNamespace(find_email=lambda job: None)
    run.email_agent = SimpleNamespace(validate_email=lambda *a: [], draft_email=lambda *a: {"subject": "s", "body": "b"})
    monkeypatch.setattr("core.services.fit_rules.fit_context", lambda *a, **k: (PROFILE, {}, None))
    monkeypatch.setattr("pipeline.orchestrator.build_cold_email", lambda *a: {"subject": "s", "body": "b"})
    job = {"title": "AI Engineer", "company": "Acme", "location": "Pune, India"}
    assert run._step_process_job(dict(job)) is True
    assert run._step_process_job(dict(job), draft=False) is False
    assert saved == [("draft", 80, True), ("found", 80, False)]
    assert run.results["good_matches"] == 2 and run.results["applications_drafted"] == 1


@pytest.fixture
def db(monkeypatch):
    client = require_isolated_test_db()
    monkeypatch.setattr(dbc, "_db_instance", client)
    tag = f"almost{uuid.uuid4().hex[:8]}"

    def add(title, flags, **extra):
        cols = {"title": title, "company": tag, "url": f"https://x.example/{uuid.uuid4().hex}", "source": "test", "status": "found",
                "scraped_at": "2026-12-30T00:00:00", "real_score": 90, "fit_flags": json.dumps(flags), **extra}
        conn = client._conn()
        with conn.cursor() as cur:
            cur.execute(f"INSERT INTO jobs ({', '.join(cols)}) VALUES ({', '.join(['%s'] * len(cols))})", tuple(cols.values()))
        conn.commit()
        client._put_conn(conn)
    yield SimpleNamespace(add=add, tag=tag, client=client)
    conn = client._conn()
    with conn.cursor() as cur:
        cur.execute("DELETE FROM jobs WHERE company = %s", (tag,))
    conn.commit()
    client._put_conn(conn)


def test_almost_fits_are_open_jobs_that_miss_one_rule_by_a_little(db, monkeypatch):
    db.add("fits", [])
    db.add("two years", ["Asks for 2+ years"])
    db.add("next level", ["Level II or above"])
    db.add("Backend Developer", ["Not one of your target roles"])
    db.add("Sales Manager", ["Not one of your target roles"])
    db.add("eight years", ["Asks for 8+ years"])
    db.add("abroad", ["Outside India (Austin, TX)"])
    db.add("two misses", ["Level II or above", "Asks for 3+ years"])
    db.add("closed", ["Asks for 2+ years"], closed_at="2026-12-31T00:00:00")
    db.add("doubtful", ["Asks for 2+ years"], real_score=20)
    import ui.app as webapp
    monkeypatch.setattr(webapp, "REQUIRE_AUTH", False)
    monkeypatch.setattr(webapp.limiter, "enabled", False)
    titles = lambda url: {j["title"] for j in webapp.app.test_client().get(url).get_json()["jobs"]}
    assert titles(f"/api/jobs?q={db.tag}&view=almost") == {"two years", "next level", "Backend Developer"}
    assert titles(f"/api/jobs?q={db.tag}") == {"fits"}


def test_openings_that_share_a_general_link_stay_separate():
    def row(title, url, slug):
        return _row(title, url=url).replace("/jobs/x", f"/jobs/{slug}")
    page = (row("AI Engineer", "https://acme.example/careers", "a") + row("AI Engineer II", "https://forms.example/f", "b")
            + row("Software Engineer", "https://forms.example/f", "c"))
    jobs, *_ = hf.fetch_jobs(None, PROFILE, _get({"ai-ml-jobs": (200, page, None)}))
    assert {j["title"]: j["url"] for j in jobs} == {
        "AI Engineer": "https://hirastra.com/jobs/a", "AI Engineer II": "https://forms.example/f",
        "Software Engineer": "https://hirastra.com/jobs/c"}
    assert all("_page" not in j for j in jobs)


@pytest.mark.parametrize("text,years", [
    ("Experience: 0-3 Yrs", (0, 3)), ("1–3 years of experience", (1, 3)), ("2 — 5 yrs", (2, 5)),
    ("0 to 2 yrs experience", (0, 2)), ("3-5 years", (3, 5)), ("2+ years", (2, None)), ("4 yrs", (4, None))])
def test_a_year_range_keeps_its_lower_end(text, years):
    from core.services.experience_bands import parse_min_max
    assert parse_min_max(text) == years


def test_the_daily_check_corrects_years_that_were_misread(db):
    from core.services.job_liveness import rescore
    db.add("misread", ["Asks for 3+ years"], jd_text="Experience: 0-3 Yrs", exp_min_years=3)
    db.add("right", [], jd_text="5+ years of experience", exp_min_years=5)
    conn = db.client._conn()
    try:
        rescore(conn)
        with conn.cursor() as cur:
            cur.execute("SELECT title, exp_min_years, exp_max_years FROM jobs WHERE company = %s", (db.tag,))
            assert {r[0]: r[1:] for r in cur.fetchall()} == {"misread": (0, 3), "right": (5, None)}
    finally:
        db.client._put_conn(conn)


def test_a_deadline_badge_is_not_part_of_the_company_name():
    row = _row().replace("Acme</p>", 'Acme<span class="badge-due">Apply by 7 Jan</span></p>')
    assert hf.parse_list(row)[0]["company"] == "Acme"
