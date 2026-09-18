"""
Phase 24 YC Scrapling POC tests — isolated, no network, no DB writes.
"""
import json
import html
import pytest
from unittest.mock import patch, MagicMock

from core.services import yc_scrapling_poc as ycp
from core.services.job_listing_gate import filter_listings, classify_listing
from core.services.job_canonical_service import compute_canonical_id

CONTRACT_KEYS = {"title", "company", "url", "source", "location", "type",
                 "hr_email", "description_snippet", "jd_text", "required_skills"}

def _contract_ok(jobs, host="ycombinator.com"):
    assert jobs
    for j in jobs:
        assert CONTRACT_KEYS.issubset(set(j.keys()))
        assert j["source"] == host
        assert str(j["url"]).lower().startswith(("http://", "https://"))

def _make_yc_html(jobs_list, component="WaasJobListingsPage"):
    """Synthetic YC data-page HTML with given jobPostings."""
    payload = {
        "component": component,
        "props": {
            "jobPostings": jobs_list
        },
        "url": "/jobs",
        "version": "1"
    }
    raw = json.dumps(payload)
    escaped = html.escape(raw)
    return f'<html><head><title>YC Jobs</title></head><body><div id="app" data-page="{escaped}"></div></body></html>'

YC_JOBS_SAMPLE = [
    {
        "id": 70576,
        "title": "Founding Product Engineer",
        "url": "/companies/seal-2/jobs/n4byaPm-founding-product-engineer",
        "applyUrl": "https://account.ycombinator.com/authenticate?continue=...",
        "location": "England, GB",
        "companyName": "Seal",
        "companyBatchName": "S20",
        "skills": ["Node.js", "PostgreSQL"]
    },
    {
        "id": 99773,
        "title": "Senior Frontend Engineer",
        "url": "/companies/authologic/jobs/Qque3dk-senior-frontend-engineer",
        "applyUrl": "https://account.ycombinator.com/authenticate?continue=...",
        "location": "Warsaw, Masovian Voivodeship, PL / Remote",
        "companyName": "Authologic",
        "skills": ["JavaScript"]
    }
]

YC_HTML_VALID = _make_yc_html(YC_JOBS_SAMPLE)
YC_HTML_NAV_ONLY = '<html><body><nav><a href="/companies">Companies</a><a href="/jobs">Jobs</a><a href="/about">About</a></nav><div>Welcome to YC</div></body></html>'
YC_HTML_EMPTY_JOBS = _make_yc_html([])
YC_HTML_MISSING_FIELDS = _make_yc_html([
    {"id": 1, "title": "", "url": "/companies/x/jobs/y", "companyName": "Acme"},
    {"id": 2, "title": "Valid Title", "url": "", "companyName": "Acme"},
    {"id": 3, "title": "No Company Job", "url": "/companies/x/jobs/z", "companyName": ""},
])
YC_HTML_UNKNOWN_COMPANY = _make_yc_html([
    {"id": 10, "title": "Backend Engineer", "url": "/companies/x/jobs/a", "location": "Remote", "companyName": ""},
])

def test_yc_valid_listing_produces_jobs():
    jobs = ycp.extract_yc_data_page(YC_HTML_VALID, "https://www.ycombinator.com/jobs/role/software-engineer", "ycombinator.com")
    assert len(jobs) == 2
    _contract_ok(jobs)
    assert jobs[0]["title"] == "Founding Product Engineer"
    assert jobs[0]["company"] == "Seal"
    assert jobs[0]["location"] == "England, GB"
    assert jobs[0]["url"] == "https://www.ycombinator.com/companies/seal-2/jobs/n4byaPm-founding-product-engineer?job_id=70576"
    # description honest empty (listing page has no description)
    assert jobs[0]["jd_text"] == ""
    assert jobs[0]["required_skills"] == ["Node.js", "PostgreSQL"]

def test_yc_title_extraction():
    jobs = ycp.extract_yc_data_page(YC_HTML_VALID, "https://www.ycombinator.com/jobs", "ycombinator.com")
    assert all(j["title"] != "Unknown Role" for j in jobs)

def test_yc_company_extraction():
    jobs = ycp.extract_yc_data_page(YC_HTML_VALID, "https://www.ycombinator.com/jobs", "ycombinator.com")
    assert jobs[0]["company"] == "Seal"
    assert jobs[1]["company"] == "Authologic"

def test_yc_location_extraction():
    jobs = ycp.extract_yc_data_page(YC_HTML_VALID, "https://www.ycombinator.com/jobs", "ycombinator.com")
    assert jobs[0]["location"] == "England, GB"
    assert jobs[1]["location"] == "Warsaw, Masovian Voivodeship, PL / Remote"

def test_yc_url_normalization():
    jobs = ycp.extract_yc_data_page(YC_HTML_VALID, "https://www.ycombinator.com/jobs", "ycombinator.com")
    for j in jobs:
        assert j["url"].startswith("https://www.ycombinator.com/companies/")
        # must carry job_id for gate posting-identifier
        assert "job_id=" in j["url"]

def test_yc_description_honest_empty():
    jobs = ycp.extract_yc_data_page(YC_HTML_VALID, "https://www.ycombinator.com/jobs", "ycombinator.com")
    for j in jobs:
        assert j["jd_text"] == ""
        assert j["description_snippet"] == ""

def test_yc_navigation_link_rejection():
    jobs = ycp.extract_yc_data_page(YC_HTML_NAV_ONLY, "https://www.ycombinator.com/jobs", "ycombinator.com")
    assert jobs == []
    # Also via parse_yc_page
    jobs2, info = ycp.parse_yc_page(YC_HTML_NAV_ONLY, "https://www.ycombinator.com/jobs", "ycombinator.com")
    assert jobs2 == []
    assert info["strategy"] == "none"

def test_yc_missing_field_honesty():
    jobs = ycp.extract_yc_data_page(YC_HTML_MISSING_FIELDS, "https://www.ycombinator.com/jobs", "ycombinator.com")
    # first two should be skipped (missing title/url), third should produce with default company
    assert len(jobs) == 1
    assert jobs[0]["title"] == "No Company Job"
    assert jobs[0]["company"] == "Company unknown"
    assert jobs[0]["url"] == "https://www.ycombinator.com/companies/x/jobs/z?job_id=3"

def test_yc_empty_jobs_no_results():
    jobs = ycp.extract_yc_data_page(YC_HTML_EMPTY_JOBS, "https://www.ycombinator.com/jobs", "ycombinator.com")
    assert jobs == []

def test_yc_legal_notice_not_applicable():
    # YC has no legal notice element like RemoteOK; empty jobPostings should be NO_RESULTS not legal
    jobs, info = ycp.parse_yc_page(YC_HTML_EMPTY_JOBS, "https://www.ycombinator.com/jobs", "ycombinator.com")
    assert jobs == []
    assert info["strategy"] == "none"

def test_yc_robots_refusal():
    with patch.object(ycp, "_robots_allowed", return_value=False):
        res = ycp.fetch_page("https://www.ycombinator.com/jobs")
    assert res["ok"] is False
    assert res["category"] == "ROBOTS_DISALLOWED"
    assert res["requests"] == 0

def test_yc_zero_llm_guarantee():
    # No LLM import or call in module
    src = open("core/services/yc_scrapling_poc.py", encoding="utf-8").read().lower()
    assert "llm" in src  # the string "llm": "not used" is present
    assert "from core.ai" not in src
    assert "import llm" not in src
    assert "openai" not in src
    assert "groq" not in src

def test_yc_no_production_write(monkeypatch):
    import ui.app
    import db.db_client
    def _blocked(*a, **k):
        raise RuntimeError("test isolation: production get_db() is blocked")
    monkeypatch.setattr(db.db_client, "get_db", _blocked)
    monkeypatch.setattr(ui.app, "get_db", _blocked)
    jobs = ycp.extract_yc_data_page(YC_HTML_VALID, "https://www.ycombinator.com/jobs", "ycombinator.com")
    assert len(jobs) == 2
    # run_yc_poc with mocked fetch
    with patch.object(ycp, "fetch_page", return_value={"ok": True, "status": 200, "html": YC_HTML_VALID, "category": "SUCCESS", "error": None, "duration_ms": 5, "requests": 1}):
        res = ycp.run_yc_poc("https://www.ycombinator.com/jobs")
    assert res["failure_category"] == "SUCCESS"
    assert len(res["jobs"]) == 2

def test_yc_gate_integration():
    jobs = ycp.extract_yc_data_page(YC_HTML_VALID, "https://www.ycombinator.com/jobs", "ycombinator.com")
    # Add substantive description to pass gate if needed? But YC jobs have empty desc; gate should still PASS via role word
    passing, nonjob = filter_listings(jobs)
    # Titles contain Engineer -> JOB even with empty desc
    assert len(passing) == 2 and nonjob == []
    for p in passing:
        verdict, _ = classify_listing(p)
        assert verdict in ("JOB", "UNDETERMINED")

def test_yc_canonical_readiness():
    jobs = ycp.extract_yc_data_page(YC_HTML_VALID, "https://www.ycombinator.com/jobs", "ycombinator.com")
    ids = [compute_canonical_id(j["title"], j["company"], j["location"], j["url"]) for j in jobs]
    assert len(set(ids)) == len(jobs) == 2
    # duplicate URL should be deduped at extraction
    dup_html = _make_yc_html(YC_JOBS_SAMPLE + YC_JOBS_SAMPLE[:1])
    jobs_dup = ycp.extract_yc_data_page(dup_html, "https://www.ycombinator.com/jobs", "ycombinator.com")
    assert len(jobs_dup) == 2  # duplicate URL collapsed

def test_yc_malformed_html_no_crash():
    malformed = "<<< not html at all {{{"
    jobs = ycp.extract_yc_data_page(malformed, "https://www.ycombinator.com/jobs", "ycombinator.com")
    assert jobs == []

def test_yc_run_poc_bounded():
    # run_yc_poc should do exactly 1 request
    with patch.object(ycp, "fetch_page", return_value={"ok": True, "status": 200, "html": YC_HTML_VALID, "category": "SUCCESS", "error": None, "duration_ms": 10, "requests": 1}) as mf:
        res = ycp.run_yc_poc()
    assert mf.call_count == 1
    assert res["requests"] == 1
    assert res["adaptive"] == "NOT REQUIRED FOR POC"
    assert res["llm"] == "not used"


# --- Detail enrichment (Phase 24B) ---

def _make_yc_detail_html(job_dict, component="WaasShowJobPage"):
    payload = {
        "component": component,
        "props": {
            "job": job_dict,
            "company": {"name": job_dict.get("companyName", ""), "slug": "test"}
        },
        "url": job_dict.get("url", "/companies/x/jobs/y"),
        "version": "1"
    }
    raw = json.dumps(payload)
    escaped = html.escape(raw)
    return f'<html><head><title>Job Detail</title></head><body><div data-page="{escaped}"></div></body></html>'


YC_DETAIL_SAMPLE = {
    "id": 70576,
    "title": "Founding Product Engineer",
    "url": "/companies/seal-2/jobs/n4byaPm-founding-product-engineer",
    "location": "England, GB",
    "companyName": "Seal",
    "description": "<p>Medical data exchange is one of the biggest unsolved problems. We are building the OS.</p>",
    "companyUrl": "/companies/seal-2"
}

YC_DETAIL_MISSING_DESC = {
    "id": 99999,
    "title": "No Desc Job",
    "url": "/companies/x/jobs/y",
    "location": "Remote",
    "companyName": "Acme",
    "description": ""
}

def test_yc_detail_valid_extraction():
    html_detail = _make_yc_detail_html(YC_DETAIL_SAMPLE)
    job = ycp.extract_yc_detail_data_page(html_detail, "https://www.ycombinator.com/companies/seal-2/jobs/n4byaPm-founding-product-engineer", "ycombinator.com")
    assert job.get("description", "").startswith("<p>")
    assert job.get("title") == "Founding Product Engineer"
    assert job.get("companyName") == "Seal"

def test_yc_detail_missing_description_honest_empty():
    html_detail = _make_yc_detail_html(YC_DETAIL_MISSING_DESC)
    job = ycp.extract_yc_detail_data_page(html_detail, "https://www.ycombinator.com/companies/x/jobs/y", "ycombinator.com")
    # extract returns raw dict, caller strips; but missing desc should be ""
    assert job.get("description") == ""
    # enrich should leave jd_text empty
    listing = ycp.extract_yc_data_page(_make_yc_html([{"id": 99999, "title": "No Desc Job", "url": "/companies/x/jobs/y", "companyName": "Acme", "location": "Remote"}]), "https://www.ycombinator.com/jobs", "ycombinator.com")
    assert listing[0]["jd_text"] == ""
    with patch.object(ycp, "fetch_page", return_value={"ok": True, "status": 200, "html": html_detail, "category": "SUCCESS", "error": None, "duration_ms": 10, "requests": 1}):
        enriched, details = ycp.enrich_yc_jobs_with_details(listing, "https://www.ycombinator.com/jobs", "ycombinator.com", max_details=1)
    assert details[0]["description_present"] is False
    assert enriched[0]["jd_text"] == ""

def test_yc_detail_listing_consistency():
    html_detail = _make_yc_detail_html(YC_DETAIL_SAMPLE)
    listing_jobs = ycp.extract_yc_data_page(YC_HTML_VALID, "https://www.ycombinator.com/jobs", "ycombinator.com")
    first = listing_jobs[0]
    with patch.object(ycp, "fetch_page", return_value={"ok": True, "status": 200, "html": html_detail, "category": "SUCCESS", "error": None, "duration_ms": 5, "requests": 1}):
        _, details = ycp.enrich_yc_jobs_with_details([first], "https://www.ycombinator.com/jobs", "ycombinator.com", max_details=1)
    assert details[0]["title_match"] is True
    assert details[0]["company_match"] is True
    assert details[0]["location_match"] is True
    assert details[0]["id_match"] is True

def test_yc_detail_malformed_no_crash():
    malformed = "<<< not html"
    job = ycp.extract_yc_detail_data_page(malformed, "https://www.ycombinator.com/companies/x/jobs/y", "ycombinator.com")
    assert job == {}
    html_bad_json = '<html><body><div data-page="{bad json}"></div></body></html>'
    job2 = ycp.extract_yc_detail_data_page(html_bad_json, "https://www.ycombinator.com/jobs", "ycombinator.com")
    assert job2 == {}

def test_yc_detail_robots_refusal():
    listing = ycp.extract_yc_data_page(YC_HTML_VALID, "https://www.ycombinator.com/jobs", "ycombinator.com")
    with patch.object(ycp, "_robots_allowed", return_value=False):
        _, details = ycp.enrich_yc_jobs_with_details(listing[:1], "https://www.ycombinator.com/jobs", "ycombinator.com", max_details=1)
    assert details[0]["fetched"] is False
    assert details[0]["category"] == "ROBOTS_DISALLOWED"

def test_yc_detail_bounded_max_5():
    # 7 listing jobs but max_details=5 should fetch only 5
    many = [{"id": i, "title": f"Job {i}", "url": f"/companies/c/jobs/{i}", "companyName": f"Co{i}", "location": "Remote"} for i in range(7)]
    html_many = _make_yc_html(many)
    listing = ycp.extract_yc_data_page(html_many, "https://www.ycombinator.com/jobs", "ycombinator.com")
    assert len(listing) == 7
    detail_html = _make_yc_detail_html({"id": 1, "title": "Job 1", "url": "/companies/c/jobs/1", "companyName": "Co1", "location": "Remote", "description": "Desc"})
    with patch.object(ycp, "fetch_page", return_value={"ok": True, "status": 200, "html": detail_html, "category": "SUCCESS", "error": None, "duration_ms": 5, "requests": 1}) as mf:
        _, details = ycp.enrich_yc_jobs_with_details(listing, "https://www.ycombinator.com/jobs", "ycombinator.com", max_details=5)
    assert len(details) == 5
    assert mf.call_count == 5

def test_yc_no_workatastartup_access():
    # YC POC allowlist is ycombinator.com only; workatastartup should be rejected
    ok, reason = ycp.check_policy("https://www.workatastartup.com/jobs")
    assert ok is False
    assert "outside" in reason.lower() or "allowlist" in reason.lower()
    res = ycp.fetch_page("https://www.workatastartup.com/jobs")
    assert res["ok"] is False
    assert res["category"] in ("UNSUPPORTED", "ROBOTS_DISALLOWED")

def test_yc_detail_gate_and_canonical():
    listing = ycp.extract_yc_data_page(YC_HTML_VALID, "https://www.ycombinator.com/jobs", "ycombinator.com")
    orig_passing, _ = filter_listings(listing)
    assert len(orig_passing) == 2
    detail_html = _make_yc_detail_html({"id": 70576, "title": "Founding Product Engineer", "url": "/companies/seal-2/jobs/n4byaPm-founding-product-engineer", "companyName": "Seal", "location": "England, GB", "description": "<p>" + "x"*500 + "</p>"})
    with patch.object(ycp, "fetch_page", return_value={"ok": True, "status": 200, "html": detail_html, "category": "SUCCESS", "error": None, "duration_ms": 5, "requests": 1}):
        enriched, _ = ycp.enrich_yc_jobs_with_details([listing[0]], "https://www.ycombinator.com/jobs", "ycombinator.com", max_details=1)
    passing2, _ = filter_listings(enriched)
    assert len(passing2) == 1
    cid1 = compute_canonical_id(listing[0]["title"], listing[0]["company"], listing[0]["location"], listing[0]["url"])
    cid2 = compute_canonical_id(enriched[0]["title"], enriched[0]["company"], enriched[0]["location"], enriched[0]["url"])
    assert cid1 == cid2
    assert len(enriched[0]["jd_text"]) >= 40


# --- Slice / coverage (Phase 25) ---

def _make_yc_listing_html_with_sidebar(jobs_list, sidebar_links):
    payload = {
        "component": "WaasJobListingsPage",
        "props": {
            "jobPostings": jobs_list,
            "sidebarLinks": sidebar_links,
            "jobCategory": "eng",
            "title": "Software Engineer jobs",
        },
        "url": "/jobs/role/software-engineer",
        "version": "1"
    }
    raw = json.dumps(payload)
    escaped = html.escape(raw)
    return f'<html><head><title>YC</title></head><body><div data-page="{escaped}"></div></body></html>'


def test_yc_sidebar_links_extraction():
    html_with_sidebar = _make_yc_listing_html_with_sidebar(YC_JOBS_SAMPLE, [["San Francisco", "/jobs/role/software-engineer/san-francisco"], ["New York", "/jobs/role/software-engineer/new-york"]])
    links = ycp.extract_yc_sidebar_links(html_with_sidebar, "https://www.ycombinator.com/jobs/role/software-engineer")
    assert links == [("San Francisco", "https://www.ycombinator.com/jobs/role/software-engineer/san-francisco"), ("New York", "https://www.ycombinator.com/jobs/role/software-engineer/new-york")]

def test_yc_sidebar_no_bruteforce():
    # Only links exposed by page are returned; no generation of arbitrary slugs
    html_no_sidebar = _make_yc_html(YC_JOBS_SAMPLE)  # no sidebarLinks key
    links = ycp.extract_yc_sidebar_links(html_no_sidebar, "https://www.ycombinator.com/jobs/role/software-engineer")
    assert links == []

def test_yc_slice_dedup_and_canonical_stability():
    # Two slices with overlapping job (same id/url) should dedup via canonical
    job_a = {"id": 1, "title": "Engineer A", "url": "/companies/a/jobs/1", "companyName": "Acme", "location": "Remote"}
    job_b = {"id": 2, "title": "Engineer B", "url": "/companies/b/jobs/2", "companyName": "Beta", "location": "Remote"}
    job_a_dup = {"id": 1, "title": "Engineer A", "url": "/companies/a/jobs/1", "companyName": "Acme", "location": "Remote"}
    html1 = _make_yc_html([job_a, job_b])
    html2 = _make_yc_html([job_a_dup])
    jobs1 = ycp.extract_yc_data_page(html1, "https://www.ycombinator.com/jobs/role/software-engineer", "ycombinator.com")
    jobs2 = ycp.extract_yc_data_page(html2, "https://www.ycombinator.com/jobs/role/software-engineer/san-francisco", "ycombinator.com")
    assert len(jobs1) == 2
    assert len(jobs2) == 1
    ids1 = set(compute_canonical_id(j["title"], j["company"], j["location"], j["url"]) for j in jobs1)
    ids2 = set(compute_canonical_id(j["title"], j["company"], j["location"], j["url"]) for j in jobs2)
    # Overlap should be 1
    assert len(ids1 & ids2) == 1
    # Deterministic URL handling: same relative url -> same absolute canonical
    assert jobs1[0]["url"] == jobs2[0]["url"]

def test_yc_slice_robots_refusal():
    with patch.object(ycp, "_robots_allowed", return_value=False):
        res = ycp.fetch_page("https://www.ycombinator.com/jobs/role/software-engineer/san-francisco")
    assert res["ok"] is False
    assert res["category"] == "ROBOTS_DISALLOWED"

def test_yc_slice_zero_llm_and_no_db(monkeypatch):
    import ui.app, db.db_client
    def _blocked(*a, **k):
        raise RuntimeError("blocked")
    monkeypatch.setattr(db.db_client, "get_db", _blocked)
    monkeypatch.setattr(ui.app, "get_db", _blocked)
    # slicing should not need DB or LLM
    html_with_sidebar = _make_yc_listing_html_with_sidebar(YC_JOBS_SAMPLE, [["SF", "/jobs/role/software-engineer/sf"]])
    links = ycp.extract_yc_sidebar_links(html_with_sidebar, "https://www.ycombinator.com/jobs/role/software-engineer")
    assert len(links) == 1
    src = open("core/services/yc_scrapling_poc.py", encoding="utf-8").read().lower()
    assert "from core.ai" not in src
    assert "import llm" not in src
