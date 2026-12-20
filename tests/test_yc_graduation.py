"""
Phase 27 — YC Scrapling graduation tests (ycombinator.com).
All HTTP mocked via yc_scrapling_poc fetch_page / parse; no network.
Proves: stable ID, SCRAPLING_HTTP, correct URL, enabled, SEARCH fallback,
no duplicate, baseline/slice extraction, 8-slice bound (9 total), no
arbitrary URL, robots refusal, native URL, no WorkAtStartup, zero LLM,
dedup/canonical, accounting, attribution, source-test.
"""
import json
import html
import pytest
from unittest.mock import patch

from core.services.job_source_service import get_job_source_service, reset_job_source_service
from core.services import job_source_adapters as ad
from core.services import yc_scrapling_poc as ypoc
from core.services.job_listing_gate import filter_listings, classify_listing
from core.services.job_canonical_service import compute_canonical_id


@pytest.fixture(autouse=True)
def isolate_service(tmp_path, monkeypatch):
    import ui.app

    def _blocked(*a, **k):
        raise RuntimeError("test isolation: production get_db() is blocked")
    monkeypatch.setattr("db.db_client.get_db", _blocked)
    monkeypatch.setattr(ui.app, "get_db", _blocked)
    reset_job_source_service()
    yield
    reset_job_source_service()


def _seeded():
    return {s.host: s for s in get_job_source_service().list_sources()}


def _make_yc_html(jobs_list, sidebar=None):
    payload = {"component": "WaasJobListingsPage", "props": {"jobPostings": jobs_list, "sidebarLinks": sidebar or [], "jobCategory": "eng"}, "url": "/jobs/role/software-engineer", "version": "1"}
    raw = json.dumps(payload)
    escaped = html.escape(raw)
    return f'<html><body><div data-page="{escaped}"></div></body></html>'


YC_SAMPLE = [
    {"id": 1, "title": "Engineer A", "url": "/companies/a/jobs/1", "companyName": "Acme", "location": "Remote"},
    {"id": 2, "title": "Engineer B", "url": "/companies/b/jobs/2", "companyName": "Beta", "location": "SF"},
]

# Registry
def test_yc_stable_id_and_scrapling():
    s = _seeded()["ycombinator.com"]
    assert s.id == "builtin-ycombinator-com"
    assert s.url == "https://www.ycombinator.com/jobs/role/software-engineer"
    assert s.source_type == "scrapling"
    assert s.adapter == "ScraplingHTTPAdapter"
    assert s.primary_mode == "SCRAPLING_HTTP"
    assert s.enabled is True
    assert s.direct_fetch_allowed is True
    assert s.search_discovery_allowed is True

def test_yc_no_duplicate_row():
    all_ids = [s.id for s in get_job_source_service().list_sources()]
    assert all_ids.count("builtin-ycombinator-com") == 1

def test_yc_fallback_search_allowed():
    s = _seeded()["ycombinator.com"]
    assert s.search_discovery_allowed is True

# Adapter — baseline extraction
def test_yc_baseline_extraction():
    src = _seeded()["ycombinator.com"]
    html_valid = _make_yc_html(YC_SAMPLE)
    with patch.object(ypoc, "fetch_page", return_value={"ok": True, "status": 200, "html": html_valid, "category": "SUCCESS", "error": None, "duration_ms": 5, "requests": 1}):
        with patch.object(ad, "search_adapter", side_effect=AssertionError("SEARCH invoked")):
            res = ad.dispatch_with_policy(src, {}, None)
    assert res[3] == "SCRAPLING_HTTP"
    assert res[4] is False
    assert len(res[0]) == 2

# Sidebar enumeration and bound
def test_yc_sidebar_max_8_and_total_9():
    src = _seeded()["ycombinator.com"]
    # baseline with 9 sidebar links (exceeds bound 8)
    sidebar = [[f"City{i}", f"/jobs/role/software-engineer/city{i}"] for i in range(9)]
    html_base = _make_yc_html(YC_SAMPLE, sidebar)
    # Each slice returns 1 job with distinct id
    def fake_fetch(url, timeout=15):
        if url == "https://www.ycombinator.com/jobs/role/software-engineer":
            return {"ok": True, "status": 200, "html": html_base, "category": "SUCCESS", "error": None, "duration_ms": 5, "requests": 1}
        # slice
        idx = int(url.split("city")[-1]) if "city" in url else 0
        job = [{"id": 10+idx, "title": f"Engineer {idx}", "url": f"/companies/c/jobs/{10+idx}", "companyName": f"Co{idx}", "location": "Remote"}]
        html_slice = _make_yc_html(job)
        return {"ok": True, "status": 200, "html": html_slice, "category": "SUCCESS", "error": None, "duration_ms": 5, "requests": 1}
    with patch.object(ypoc, "fetch_page", side_effect=fake_fetch):
        with patch.object(ad, "search_adapter", side_effect=AssertionError("SEARCH")):
            jobs, cat, err, raw = ad.scrapling_http_adapter(src)
    # baseline 2 + 8 slices *1 =10 (9th slice truncated, not fetched)
    assert cat == "SUCCESS"
    assert len(jobs) == 10
    # Ensure 9th city not fetched (would have been Co8)
    assert not any("Co8" in j["company"] for j in jobs)

def test_yc_no_arbitrary_url_generation():
    src = _seeded()["ycombinator.com"]
    html_base = _make_yc_html(YC_SAMPLE, [["SF", "/jobs/role/software-engineer/san-francisco"]])
    fetched_urls = []
    def fake_fetch(url, timeout=15):
        fetched_urls.append(url)
        if url == "https://www.ycombinator.com/jobs/role/software-engineer":
            return {"ok": True, "status": 200, "html": html_base, "category": "SUCCESS", "error": None, "duration_ms": 5, "requests": 1}
        html_slice = _make_yc_html([{"id": 99, "title": "Engineer X", "url": "/companies/c/jobs/99", "companyName": "CoX", "location": "Remote"}])
        return {"ok": True, "status": 200, "html": html_slice, "category": "SUCCESS", "error": None, "duration_ms": 5, "requests": 1}
    with patch.object(ypoc, "fetch_page", side_effect=fake_fetch):
        ad.scrapling_http_adapter(src)
    # Only baseline + 1 exposed slice should be fetched
    assert len(fetched_urls) == 2
    assert fetched_urls[1] == "https://www.ycombinator.com/jobs/role/software-engineer/san-francisco"
    # No brute-force like /jobs/role/other-role
    assert not any("other-role" in u for u in fetched_urls)

def test_yc_robots_refusal_falls_back():
    src = _seeded()["ycombinator.com"]
    with patch.object(ypoc, "fetch_page", return_value={"ok": False, "status": 0, "html": "", "category": "ROBOTS_DISALLOWED", "error": "NOT_FETCHED: robots", "duration_ms": 5, "requests": 0}):
        fb_jobs = [{"title": "T", "company": "C", "url": "https://ycombinator.com/companies/c/jobs/1?job_id=1", "source": "ycombinator.com", "location": "Remote", "type": "fulltime", "hr_email": None, "description_snippet": "x", "jd_text": "x", "required_skills": []}]
        with patch.object(ad, "search_adapter", return_value=(fb_jobs, "SUCCESS", None, 5, [])):
            res = ad.dispatch_with_policy(src, {}, None)
    assert res[3] == "SEARCH" and res[4] is True and res[5] == "ROBOTS_DISALLOWED"

def test_yc_missing_field_honesty():
    src = _seeded()["ycombinator.com"]
    html_missing = _make_yc_html([{"id": 1, "title": "", "url": "/companies/a/jobs/1", "companyName": "Acme"}])
    with patch.object(ypoc, "fetch_page", return_value={"ok": True, "status": 200, "html": html_missing, "category": "SUCCESS", "error": None, "duration_ms": 5, "requests": 1}):
        jobs, cat, err, raw = ad.scrapling_http_adapter(src)
    assert jobs == [] and cat == "NO_RESULTS"

def test_yc_native_url_preservation():
    src = _seeded()["ycombinator.com"]
    html_valid = _make_yc_html(YC_SAMPLE)
    with patch.object(ypoc, "fetch_page", return_value={"ok": True, "status": 200, "html": html_valid, "category": "SUCCESS", "error": None, "duration_ms": 5, "requests": 1}):
        jobs, _, _, _ = ad.scrapling_http_adapter(src)
    for j in jobs:
        assert j["url"].startswith("https://www.ycombinator.com/companies/")
        assert j["source"] == "ycombinator.com"
        assert "workatastartup" not in j["url"].lower()

def test_yc_no_workatstartup_and_zero_llm():
    src = _seeded()["ycombinator.com"]
    html_valid = _make_yc_html(YC_SAMPLE)
    with patch.object(ypoc, "fetch_page", return_value={"ok": True, "status": 200, "html": html_valid, "category": "SUCCESS", "error": None, "duration_ms": 5, "requests": 1}):
        jobs, cat, _, raw = ad.scrapling_http_adapter(src)
        assert cat == "SUCCESS"
    # zero LLM/provider check
    import pathlib
    src_txt = pathlib.Path("core/services/job_source_adapters.py").read_text()
    # YC branch should not import Tavily or llm
    yc_branch = src_txt[src_txt.find("ycombinator.com"):src_txt.find("ycombinator.com")+2000]
    assert "tavily" not in yc_branch.lower()
    assert "llm" not in yc_branch.lower()

# Dedup / canonical
def test_yc_dedup_baseline_slice_and_cross_slice():
    src = _seeded()["ycombinator.com"]
    # baseline has Engineer A, slice has same Engineer A duplicate + new C
    html_base = _make_yc_html(YC_SAMPLE, [["SF", "/jobs/role/software-engineer/san-francisco"]])
    html_slice = _make_yc_html([{"id": 1, "title": "Engineer A", "url": "/companies/a/jobs/1", "companyName": "Acme", "location": "Remote"}, {"id": 3, "title": "Engineer C", "url": "/companies/c/jobs/3", "companyName": "Gamma", "location": "Remote"}])
    def fake_fetch(url, timeout=15):
        if url == "https://www.ycombinator.com/jobs/role/software-engineer":
            return {"ok": True, "status": 200, "html": html_base, "category": "SUCCESS", "error": None, "duration_ms": 5, "requests": 1}
        return {"ok": True, "status": 200, "html": html_slice, "category": "SUCCESS", "error": None, "duration_ms": 5, "requests": 1}
    with patch.object(ypoc, "fetch_page", side_effect=fake_fetch):
        jobs, cat, _, _ = ad.scrapling_http_adapter(src)
    assert cat == "SUCCESS"
    ids = [compute_canonical_id(j["title"], j["company"], j["location"], j["url"]) for j in jobs]
    assert len(ids) == len(set(ids)) == 3
    assert any("Gamma" == j["company"] for j in jobs)

def test_yc_canonical_stability():
    html_valid = _make_yc_html(YC_SAMPLE)
    with patch.object(ypoc, "fetch_page", return_value={"ok": True, "status": 200, "html": html_valid, "category": "SUCCESS", "error": None, "duration_ms": 5, "requests": 1}):
        jobs1, _, _, _ = ad.scrapling_http_adapter(_seeded()["ycombinator.com"])
        jobs2, _, _, _ = ad.scrapling_http_adapter(_seeded()["ycombinator.com"])
    ids1 = sorted(compute_canonical_id(j["title"], j["company"], j["location"], j["url"]) for j in jobs1)
    ids2 = sorted(compute_canonical_id(j["title"], j["company"], j["location"], j["url"]) for j in jobs2)
    assert ids1 == ids2

# Attribution & accounting
def test_yc_attribution_and_accounting():
    src = _seeded()["ycombinator.com"]
    html_valid = _make_yc_html(YC_SAMPLE)
    with patch.object(ypoc, "fetch_page", return_value={"ok": True, "status": 200, "html": html_valid, "category": "SUCCESS", "error": None, "duration_ms": 5, "requests": 1}):
        with patch.object(ad, "search_adapter", side_effect=AssertionError("SEARCH")):
            res = ad.dispatch_with_policy(src, {}, None)
    jobs, cat, err, mode, fb, pf, raw, att = res
    assert mode == "SCRAPLING_HTTP" and not fb
    assert all(j["source"] == "ycombinator.com" for j in jobs)
    assert all("ycombinator.com" in j["url"] for j in jobs)
    # accounting: jobs_new+duplicate == normalized after reconciliation (tested via builtin)
    # For direct adapter, jobs_new will be reconciled in orchestrator, but raw count correct
    assert raw == 2

# Source-test endpoint
def test_yc_source_test_endpoint():
    from ui.app import app
    app.config["TESTING"] = True
    c = app.test_client()
    jobs = [{"title": "Engineer A", "company": "Acme", "url": "https://www.ycombinator.com/companies/a/jobs/1?job_id=1", "source": "ycombinator.com", "location": "Remote", "type": "fulltime", "hr_email": None, "description_snippet": "", "jd_text": "", "required_skills": []}]
    ret = (jobs, "SUCCESS", None, "SCRAPLING_HTTP", False, None, 2, [])
    with patch("core.services.job_source_adapters.dispatch_with_policy", return_value=ret):
        resp = c.post("/api/job-sources/builtin-ycombinator-com/test")
    assert resp.status_code == 200
    r = resp.json["result"]
    assert r["mode"] == "SCRAPLING_HTTP"
    assert r["adapter"] == "ScraplingHTTPAdapter"
    assert r["fallback_used"] is False
    assert r["provider_attempts"] == []
