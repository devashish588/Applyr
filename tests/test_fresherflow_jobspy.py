"""FresherFlow feed + JobSpy board adapters (offline)."""
import json
from datetime import datetime, timezone
from types import SimpleNamespace

from core.services import fresherflow_feed as ff
from core.services import jobspy_source as js
from core.services.job_source_adapters import _mode_to_adapter, dispatch_with_policy
from core.services.job_source_service import _classify_url, _policy_for_host

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)


def _ff_row(**kw):
    row = {"id": "1", "status": "PUBLISHED", "title": "AI Engineer Intern", "company": "Acme",
           "locations": ["Bengaluru"], "workMode": "ONSITE", "employmentTypes": ["INTERNSHIP"],
           "jobFunction": "Software Engineering", "requiredSkills": ["Python", "PyTorch"],
           "postedAt": "2026-12-20T02:00:00.000Z", "expiresAt": "2026-12-30T23:59:00.000Z",
           "applyLink": "https://acme.example/careers/1"}
    row.update(kw)
    return row


def test_fresherflow_select_filters_expired_old_and_unmatched():
    rows = [
        _ff_row(id="ok"),
        _ff_row(id="expired", expiresAt="2026-12-01T00:00:00Z"),
        _ff_row(id="old", postedAt="2026-09-01T00:00:00Z"),
        _ff_row(id="other-role", title="Sales Associate", jobFunction="Sales"),
        _ff_row(id="draft", status="DRAFT"),
        _ff_row(id="nolink", applyLink=None, sourceLink=None),
    ]
    picked = ff.select_rows(rows, ["ai", "engineer"], now=NOW)
    assert [r["id"] for r in picked] == ["ok"]
    assert ff.select_rows(rows, ["ai"], fulltime_only=True, now=NOW) == []


def test_fresherflow_to_job_shape():
    job = ff.to_job(_ff_row(workMode="REMOTE", employmentTypes=["FULL_TIME"], experienceMin=0, experienceMax=1))
    assert job["type"] == "newgrad" and job["source"] == "fresherflow.in"
    assert job["location"] == "Remote, Bengaluru, India"
    assert job["posted_at"] == "2026-12-20T02:00:00"
    assert "Skills: Python, PyTorch" in job["jd_text"] and "Experience: 0-1 years" in job["jd_text"]


def test_fresherflow_fetch_errors_and_success(monkeypatch):
    monkeypatch.setattr(ff, "datetime", type("D", (datetime,), {"now": staticmethod(lambda tz=None: NOW)}))
    src = SimpleNamespace(url=ff.FEED_URL, host="cdn.fresherflow.in", name="FresherFlow")
    feed = json.dumps({"opportunities": [_ff_row()]})
    prof = {"job_preferences": {"target_roles": ["AI Engineer"]}}
    jobs, cat, err, raw = ff.fetch_jobs(src, prof, lambda u: (200, feed, None))
    assert (cat, len(jobs), raw) == ("SUCCESS", 1, 1)
    assert ff.fetch_jobs(src, prof, lambda u: (503, "", "HTTP_ERROR"))[1] == "HTTP_ERROR"
    assert ff.fetch_jobs(src, prof, lambda u: (200, "<html>", None))[1] == "PARSER_ERROR"
    assert ff.fetch_jobs(src, prof, lambda u: (200, '{"opportunities": []}', None))[1] == "SCHEMA_CHANGED"


def test_jobspy_site_terms_location_country(monkeypatch):
    monkeypatch.delenv("JOBSPY_LOCATION", raising=False)
    monkeypatch.delenv("JOBSPY_COUNTRY", raising=False)
    assert js.site_for("naukri.com") == "naukri" and js.site_for("in.indeed.com") == "indeed"
    assert js.site_for("example.com") is None
    prof = {"personal": {"city": "Pune"}, "job_preferences": {"target_roles": ["Backend Engineer"]}}
    assert js.search_terms(prof, {"roles_json": ["ml engineer", "ML Engineer", "data scientist", "x"]}) == ["Backend Engineer", "ml engineer", "data scientist", "x"]
    assert js.search_terms(prof, None) == ["Backend Engineer"]
    assert js.search_terms({}, None) == ["software engineer"]
    assert js.search_location(prof) == "Pune" and js.country_for("Pune") == "india"
    assert js.search_location({"job_preferences": {"target_locations": ["Remote", "Austin, TX"]}}) == "Austin, Tx"
    assert js.search_location({"job_preferences": {"target_locations": ["Remote", "San Francisco", "New York"]}}) == ""
    assert js.country_for("Austin, TX") == "usa"


def test_jobspy_fetch_maps_rows_and_dedups():
    calls = []
    rows = [
        {"title": "ML Engineer (Fresher)", "company": "Stage-X", "job_url": "https://in.indeed.com/viewjob?jk=1",
         "location": "KA, India", "date_posted": datetime(2026, 12, 20).date(), "job_type": "fulltime",
         "min_amount": 600000.0, "max_amount": 900000.0, "currency": "INR", "interval": "yearly",
         "description": "Build models", "is_remote": float("nan")},
        {"title": "ML Intern", "company": "Y", "job_url": "https://in.indeed.com/viewjob?jk=2", "job_type": "internship"},
        {"title": "", "job_url": "https://x"},
    ]

    def fake(**kw):
        calls.append(kw)
        return rows

    src = SimpleNamespace(host="in.indeed.com")
    prof = {"personal": {"city": "Bengaluru"}, "job_preferences": {"target_roles": ["ML Engineer", "Data Scientist"], "fulltime_only": True}}
    jobs, cat, err, raw = js.fetch_jobs(src, prof, None, scrape=fake)
    assert cat == "SUCCESS" and raw == 12 and len(calls) == 4  # two roles, near the city and in all of India
    assert calls[0]["country_indeed"] == "india" and calls[0]["location"] == "Bengaluru"
    assert [j["title"] for j in jobs] == ["ML Engineer (Fresher)"]  # intern dropped, dup + blank dropped
    j = jobs[0]
    assert j["posted_at"] == "2026-12-20" and j["source"] == "in.indeed.com"
    assert j["jd_text"].startswith("Salary: INR 600,000-900,000 per yearly")


def test_jobspy_errors_are_categorised():
    src = SimpleNamespace(host="linkedin.com")
    boom = lambda **kw: (_ for _ in ()).throw(RuntimeError("429 Too Many Requests"))
    assert js.fetch_jobs(src, None, None, scrape=boom)[1] == "RATE_LIMITED"
    assert js.fetch_jobs(src, None, None, scrape=lambda **kw: [])[1] == "NO_RESULTS"
    assert js.fetch_jobs(SimpleNamespace(host="example.com"), None, None)[1] == "UNSUPPORTED"


def test_routing_and_policy_cannot_be_overridden_by_role():
    assert _classify_url("https://cdn.fresherflow.in/feeds/feed-index.json") == ("fresherflow", "FresherFlowAdapter")
    assert _classify_url("https://www.naukri.com/jobspy", "jobspy") == ("jobspy", "JobSpyAdapter")
    assert _policy_for_host("naukri.com", "jobspy", explicit_role="JOB_BOARD") == ("JOB_BOARD", "JOBSPY", True, False)
    assert _policy_for_host("raw.githubusercontent.com", "github_list", explicit_role="FEED")[1] == "GITHUB_LIST"
    assert _mode_to_adapter("JOBSPY") == "JobSpyAdapter" and _mode_to_adapter("FRESHERFLOW") == "FresherFlowAdapter"


def test_dispatch_with_policy_runs_jobspy(monkeypatch):
    monkeypatch.setattr(js, "_scrape", lambda **kw: [{"title": "AI Engineer", "company": "Z", "job_url": "https://naukri.com/j/1"}])
    monkeypatch.setitem(__import__("sys").modules, "jobspy", SimpleNamespace())
    src = SimpleNamespace(url="https://www.naukri.com/jobspy", host="naukri.com", name="Naukri",
                          source_role="JOB_BOARD", primary_mode="JOBSPY", direct_fetch_allowed=True,
                          search_discovery_allowed=False, source_type="jobspy", adapter="JobSpyAdapter")
    jobs, cat, err, mode, *_ = dispatch_with_policy(src, {"job_preferences": {"target_roles": ["AI Engineer"]}}, None)
    assert (cat, mode, len(jobs)) == ("SUCCESS", "JOBSPY", 1)


def test_robots_4xx_means_no_rules_and_is_cached(monkeypatch):
    from core.services import job_source_adapters as a
    a._ROBOTS_CACHE.clear()
    calls = []

    class R:
        def __init__(self, code, text=""):
            self.status_code, self.text = code, text

    def fake_get(url, **kw):
        calls.append((url, kw["headers"]["User-Agent"]))
        return R(403) if "cdn" in url else R(200, "User-agent: *\nDisallow: /private\n")

    monkeypatch.setattr(a.requests, "get", fake_get)
    assert a._robots_allowed("https://cdn.example/feeds/x.json") is True
    assert a._robots_allowed("https://site.example/jobs") is True
    assert a._robots_allowed("https://site.example/private/a") is False
    assert a._robots_allowed("https://site.example/jobs/2") is True
    assert len(calls) == 2 and all(ua == a.UA for _, ua in calls)  # one fetch per origin, our UA
    a._ROBOTS_CACHE.clear()


def test_jobspy_ignores_template_city(monkeypatch):
    monkeypatch.delenv("JOBSPY_LOCATION", raising=False)
    prof = {"personal": {"city": "Your City"}, "job_preferences": {"target_locations": ["Remote", "Bengaluru"]}}
    assert js.search_location(prof) == "Bengaluru"


def test_jobspy_drops_titles_outside_the_users_roles():
    rows = [{"title": "Engagement Manager", "job_url": "https://n/1"}, {"title": "ML Engineer", "job_url": "https://n/2"}]
    prof = {"job_preferences": {"target_roles": ["ML Engineer"]}}
    jobs, cat, *_ = js.fetch_jobs(SimpleNamespace(host="naukri.com"), prof, None, scrape=lambda **kw: rows)
    assert [j["title"] for j in jobs] == ["ML Engineer"]
