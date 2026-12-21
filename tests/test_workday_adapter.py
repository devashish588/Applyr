"""Workday ATS adapter: URL parsing, role search, pagination, fallbacks (HTTP mocked)."""
from types import SimpleNamespace

import pytest

from core.services import job_source_adapters as ja
from core.services.job_source_service import _classify_url

SITE = "https://acme.wd5.myworkdayjobs.com/External"


@pytest.fixture(autouse=True)
def _robots_allow(monkeypatch):
    # Keep tests offline: robots.txt is checked once per tenant via _robots_allowed.
    monkeypatch.setattr(ja, "_robots_allowed", lambda url: True)


def _src(url=SITE):
    return SimpleNamespace(url=url, name="Acme", host="acme.wd5.myworkdayjobs.com")


@pytest.mark.parametrize("url,expected", [
    (SITE, ("https://acme.wd5.myworkdayjobs.com", "acme", "External")),
    ("https://acme.wd5.myworkdayjobs.com/en-US/External", ("https://acme.wd5.myworkdayjobs.com", "acme", "External")),
    ("https://acme.wd103.myworkdayjobs.com/External/job/Pune/SDE_R1", ("https://acme.wd103.myworkdayjobs.com", "acme", "External")),
    ("https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/External/jobs", ("https://acme.wd5.myworkdayjobs.com", "acme", "External")),
])
def test_workday_parts(url, expected):
    assert ja._workday_parts(url) == expected


def test_workday_parts_rejects_non_workday_and_bare_host():
    assert ja._workday_parts("https://boards.greenhouse.io/acme") is None
    assert ja._workday_parts("https://acme.wd5.myworkdayjobs.com/") is None


def test_workday_url_classified_as_ats():
    assert _classify_url(SITE)[0] == "ats"


def _posting(i):
    return {"title": f"Engineer {i}", "externalPath": f"/job/Pune/Engineer_R{i}", "locationsText": "Pune"}


def _fake_api(calls, list_pages):
    """list_pages: searchText -> list of jobPostings pages (each a list)."""
    def fake(method, url, body=None, **kw):
        calls.append((method, url, body))
        if method == "POST":
            pages = list_pages.get(body["searchText"], [[]])
            idx = body["offset"] // ja.WORKDAY_PAGE
            page = pages[idx] if idx < len(pages) else []
            total = sum(len(p) for p in pages)
            return 200, {"total": total, "jobPostings": page}, None
        path = url.split("/External", 1)[1]
        return 200, {"jobPostingInfo": {
            "externalUrl": f"{SITE}{path}", "location": "Pune, India",
            "jobDescription": "<p>Build <b>things</b></p>"}}, None
    return fake


def test_searches_target_role_and_enriches_from_detail(monkeypatch):
    calls = []
    monkeypatch.setattr(ja, "_http_json", _fake_api(calls, {"AI Engineer": [[_posting(1), _posting(2)]]}))
    monkeypatch.setattr(ja.time, "sleep", lambda s: None)
    profile = {"job_preferences": {"target_roles": ["AI Engineer", {"role": "SDE"}]}}

    jobs, cat, err, raw = ja.ats_adapter(_src(), profile)

    assert cat == "SUCCESS" and err is None and raw == 2
    first_post = next(c for c in calls if c[0] == "POST")
    assert first_post[1] == "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/External/jobs"
    assert first_post[2]["searchText"] == "AI Engineer" and first_post[2]["limit"] == 20
    assert jobs[0]["title"] == "Engineer 1"
    assert jobs[0]["url"] == f"{SITE}/job/Pune/Engineer_R1"
    assert jobs[0]["location"] == "Pune, India"
    assert jobs[0]["jd_text"] == "Build things"
    assert jobs[0]["company"] == "Acme"


def test_falls_back_to_newest_when_role_search_empty(monkeypatch):
    calls = []
    monkeypatch.setattr(ja, "_http_json", _fake_api(calls, {"": [[_posting(9)]]}))
    monkeypatch.setattr(ja.time, "sleep", lambda s: None)
    jobs, cat, _, _ = ja.ats_adapter(_src(), {"job_preferences": {"target_roles": ["Quantum Chef"]}})
    searched = [c[2]["searchText"] for c in calls if c[0] == "POST"]
    assert searched == ["Quantum Chef", ""]
    assert cat == "SUCCESS" and jobs[0]["title"] == "Engineer 9"


def test_pages_in_20s_and_caps_at_max(monkeypatch):
    calls = []
    pages = [[_posting(i) for i in range(20)], [_posting(i) for i in range(20, 40)]]
    monkeypatch.setattr(ja, "_http_json", _fake_api(calls, {"": pages}))
    monkeypatch.setattr(ja.time, "sleep", lambda s: None)
    jobs, cat, _, raw = ja.ats_adapter(_src(), None)
    offsets = [c[2]["offset"] for c in calls if c[0] == "POST"]
    assert offsets == [0, 20]
    assert cat == "SUCCESS" and len(jobs) == raw == ja.WORKDAY_MAX_JOBS


def test_list_error_category_propagates(monkeypatch):
    monkeypatch.setattr(ja, "_http_json", lambda m, u, b=None, **kw: (429, None, "RATE_LIMITED"))
    jobs, cat, err, raw = ja.ats_adapter(_src(), None)
    assert (jobs, cat, raw) == ([], "RATE_LIMITED", 0) and "429" in err


def test_detail_failure_keeps_job_from_list(monkeypatch):
    def fake(method, url, body=None, **kw):
        if method == "POST":
            return 200, {"total": 1, "jobPostings": [_posting(1)]}, None
        return 500, None, "HTTP_ERROR"
    monkeypatch.setattr(ja, "_http_json", fake)
    monkeypatch.setattr(ja.time, "sleep", lambda s: None)
    jobs, cat, _, _ = ja.ats_adapter(_src(), None)
    assert cat == "SUCCESS" and jobs[0]["url"] == f"{SITE}/job/Pune/Engineer_R1" and jobs[0]["location"] == "Pune"


def test_no_jobs_is_no_results(monkeypatch):
    monkeypatch.setattr(ja, "_http_json", lambda m, u, b=None, **kw: (200, {"total": 0, "jobPostings": []}, None))
    assert ja.ats_adapter(_src(), None)[1] == "NO_RESULTS"


def test_robots_disallow_checked_once_and_stops(monkeypatch):
    checked, calls = [], []
    monkeypatch.setattr(ja, "_robots_allowed", lambda url: checked.append(url) or False)
    monkeypatch.setattr(ja, "_http_json", lambda *a, **kw: calls.append(a))
    jobs, cat, _, _ = ja.ats_adapter(_src(), None)
    assert cat == "ROBOTS_DISALLOWED" and jobs == [] and calls == []
    assert checked == ["https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/External/jobs"]


def test_url_without_site_is_unsupported():
    assert ja.ats_adapter(_src("https://acme.wd5.myworkdayjobs.com/"), None)[1] == "UNSUPPORTED"
