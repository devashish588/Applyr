"""Board posting relevance ranking."""
import json
from types import SimpleNamespace

from core.services import job_source_adapters as a
from core.services.relevance import Posting, preferred_locations, rank

PROFILE = {"personal": {"city": "Bengaluru"},
           "job_preferences": {"target_roles": ["Machine Learning Engineer", "Data Scientist"], "remote_ok": True}}


def test_template_locations_are_ignored():
    tpl = {"personal": {"city": "Your City"}, "job_preferences": {"target_locations": ["Remote", "San Francisco", "New York"]}}
    assert preferred_locations(tpl) == ["remote"]
    assert preferred_locations(PROFILE) == ["bengaluru", "remote"]


def test_rank_keeps_role_matches_prefers_location_junior_and_new():
    ps = [
        Posting("Account Executive", "Bengaluru", "2026-12-20"),
        Posting("Senior Machine Learning Engineer", "Bengaluru", "2026-12-20"),
        Posting("Machine Learning Engineer I", "Bengaluru", "2026-12-01"),
        Posting("Machine Learning Engineer I", "Bengaluru", "2026-12-19"),
        Posting("Data Scientist", "London", "2026-12-20"),
    ]
    picked, matched = rank(ps, PROFILE, None, limit=3)
    assert matched == 4  # account executive dropped
    assert [(p.title, p.posted) for p in picked] == [
        ("Machine Learning Engineer I", "2026-12-19"), ("Machine Learning Engineer I", "2026-12-01"),
        ("Data Scientist", "2026-12-20")]


def test_greenhouse_reads_whole_board_and_picks_relevant(monkeypatch):
    jobs = [{"title": f"Sales Rep {i}", "location": {"name": "NYC"}, "absolute_url": f"https://x/{i}", "content": ""} for i in range(40)]
    jobs.append({"title": "Data Scientist", "location": {"name": "Bengaluru, India"}, "absolute_url": "https://x/ds",
                 "content": "&lt;p&gt;Build &amp;amp; ship models&lt;/p&gt;", "first_published": "2026-12-18T10:00:00-05:00"})
    seen = {}
    def fake_get(url, **kw):
        seen["url"] = url
        return 200, json.dumps({"jobs": jobs}), None
    monkeypatch.setattr(a, "_http_get", fake_get)
    src = SimpleNamespace(url="https://boards.greenhouse.io/acme", name="Acme", host="boards.greenhouse.io")
    out, cat, err, raw = a.ats_adapter(src, PROFILE, None)
    assert seen["url"].endswith("/acme/jobs?content=true")
    assert (cat, raw, [j["title"] for j in out]) == ("SUCCESS", 41, ["Data Scientist"])
    assert out[0]["jd_text"] == "Build &amp; ship models" and out[0]["posted_at"] == "2026-12-18T10:00:00"


def test_board_with_no_matching_roles_reports_no_results(monkeypatch):
    monkeypatch.setattr(a, "_http_get", lambda u, **kw: (200, json.dumps([{"text": "Legal Counsel", "categories": {"location": "Pune"}}]), None))
    src = SimpleNamespace(url="https://jobs.lever.co/acme", name="Acme", host="jobs.lever.co")
    out, cat, err, raw = a.ats_adapter(src, PROFILE, None)
    assert (out, cat, raw) == ([], "NO_RESULTS", 1) and "none of 1 openings matching your target roles" in err


def test_senior_users_get_senior_roles_first():
    ps = [Posting("Machine Learning Engineer I", "Bengaluru"), Posting("Senior Machine Learning Engineer", "London")]
    senior = {**PROFILE, "job_preferences": {**PROFILE["job_preferences"], "experience_level": "senior"}}
    assert [p.title for p in rank(ps, senior)[0]] == ["Senior Machine Learning Engineer", "Machine Learning Engineer I"]
    assert [p.title for p in rank(ps, PROFILE)[0]] == ["Machine Learning Engineer I", "Senior Machine Learning Engineer"]


def test_prioritise_orders_without_dropping():
    from core.services.relevance import prioritise
    jobs = [{"title": "Office Manager"}, {"title": "Senior Data Scientist", "location": "Bengaluru"},
            {"title": "Data Scientist", "location": "Bengaluru", "posted_at": "2026-12-20"},
            {"title": "Data Scientist", "location": "Paris", "posted_at": "2026-12-21"}]
    assert [ (j["title"], j.get("location")) for j in prioritise(jobs, PROFILE)] == [
        ("Data Scientist", "Bengaluru"), ("Data Scientist", "Paris"), ("Senior Data Scientist", "Bengaluru"), ("Office Manager", None)]
