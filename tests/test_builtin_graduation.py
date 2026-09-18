"""
Phase 21 — BuiltIn Scrapling HTTP graduation tests (single source).

All HTTP mocked (patch scrapling_poc.fetch_page); no external network.
Proves: policy selection, direct success without fallback, truthful SEARCH
fallback on robots/HTTP/parse failures, shared-extractor contract (company,
location, URL, description, nav rejection), gate/canonical/dedup,
attribution, source-test endpoint, no DB writes, and the other 11 sources
unchanged.
"""
import pytest
from unittest.mock import patch

from core.services.job_source_service import get_job_source_service, reset_job_source_service
from core.services import job_source_adapters as ad
from core.services import scrapling_poc as poc
from core.services.job_listing_gate import filter_listings, classify_listing
from core.services.job_canonical_service import compute_canonical_id
from tests.test_scrapling_poc import CARD_HTML, PLAIN_HTML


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


def _ok_fetch(html):
    return {"ok": True, "status": 200, "html": html, "category": "SUCCESS",
            "error": None, "duration_ms": 5, "requests": 1}


def _fail_fetch(cat, err):
    return {"ok": False, "status": 0, "html": "", "category": cat,
            "error": err, "duration_ms": 5, "requests": 1}


def _job(title="Audio Engineer", url="https://builtin.com/job/audio-engineer/11131155"):
    return {"title": title, "company": "SciPlay", "url": url, "source": "builtin.com",
            "location": "Cedar Falls, IA, USA", "type": "fulltime", "hr_email": None,
            "description_snippet": "Convert and adapt slot-machine audio for releases.",
            "jd_text": "Convert and adapt slot-machine audio for releases.", "required_skills": []}


# 1. Policy selects SCRAPLING_HTTP
def test_builtin_policy_selects_scrapling_http():
    s = _seeded()["builtin.com"]
    assert s.url == "https://builtin.com/jobs"
    assert s.source_type == "scrapling"
    assert s.adapter == "ScraplingHTTPAdapter"
    assert s.source_role == "JOB_BOARD"
    assert s.primary_mode == "SCRAPLING_HTTP"
    assert s.direct_fetch_allowed is True
    assert s.search_discovery_allowed is True
    assert s.enabled is True


def test_classify_and_mode_mapping():
    from core.services.job_source_service import _classify_url
    st, adapter = _classify_url("https://builtin.com/jobs", "scrapling")
    assert (st, adapter) == ("scrapling", "ScraplingHTTPAdapter")
    assert ad._mode_to_adapter("SCRAPLING_HTTP") == "ScraplingHTTPAdapter"
    assert ad._mode_to_adapter("scrapling_http") == "ScraplingHTTPAdapter"


# 2. Direct success -> no SEARCH fallback
def test_direct_success_no_fallback():
    src = _seeded()["builtin.com"]
    with patch.object(poc, "fetch_page", return_value=_ok_fetch(CARD_HTML)):
        with patch.object(ad, "search_adapter", side_effect=AssertionError("SEARCH invoked")):
            res = ad.dispatch_with_policy(src, {}, None)
    assert len(res) == 8
    jobs, cat, err, mode, fb, pf, raw, att = res
    assert cat == "SUCCESS", err
    assert mode == "SCRAPLING_HTTP"
    assert fb is False
    assert pf is None
    assert raw == 2 and len(jobs) == 2
    assert att == []


# 3-6. Refusal/failure -> truthful SEARCH fallback with primary_failure preserved
def _fallback_case(fetch_res, pf_expected):
    src = _seeded()["builtin.com"]
    fb_jobs = [_job("Fallback Role", "https://builtin.com/job/fallback/9")]
    with patch.object(poc, "fetch_page", return_value=fetch_res):
        with patch.object(ad, "search_adapter", return_value=(fb_jobs, "SUCCESS", None, 10, [])):
            res = ad.dispatch_with_policy(src, {}, None)
    jobs, cat, err, mode, fb, pf, raw, att = res
    assert mode == "SEARCH"
    assert fb is True
    assert pf == pf_expected
    return res


def test_robots_refusal_falls_back():
    res = _fallback_case(_fail_fetch("ROBOTS_DISALLOWED", "NOT_FETCHED: robots"), "ROBOTS_DISALLOWED")
    assert res[1] == "SUCCESS"


def test_http_failure_falls_back():
    _fallback_case(_fail_fetch("HTTP_ERROR", "HTTP 500 empty/unusable body"), "HTTP_ERROR")


def test_parse_failure_falls_back():
    src = _seeded()["builtin.com"]
    fb_jobs = [_job("Fallback Role", "https://builtin.com/job/fallback/9")]
    with patch.object(poc, "fetch_page", return_value=_ok_fetch(CARD_HTML)):
        with patch.object(poc, "parse_page", side_effect=ValueError("boom")):
            with patch.object(ad, "search_adapter", return_value=(fb_jobs, "SUCCESS", None, 10, [])):
                res = ad.dispatch_with_policy(src, {}, None)
    assert res[3] == "SEARCH" and res[4] is True and res[5] == "PARSER_ERROR"


# 7. actual_mode correct on direct path (covered in 2) + adapter-level mapping
def test_adapter_returns_contract_tuple():
    src = _seeded()["builtin.com"]
    with patch.object(poc, "fetch_page", return_value=_ok_fetch(CARD_HTML)):
        res = ad.scrapling_http_adapter(src)
    assert len(res) == 4
    jobs, cat, err, raw = res
    assert cat == "SUCCESS" and err is None and raw == 2


def test_adapter_empty_page_no_results():
    src = _seeded()["builtin.com"]
    with patch.object(poc, "fetch_page", return_value=_ok_fetch(PLAIN_HTML)):
        jobs, cat, err, raw = ad.scrapling_http_adapter(src)
    assert jobs == [] and cat == "NO_RESULTS" and raw == 0


def test_adapter_rejects_non_builtin_host():
    src = _seeded()["dice.com"]
    with patch.object(poc, "fetch_page", side_effect=AssertionError("must not fetch")):
        jobs, cat, err, raw = ad.scrapling_http_adapter(src)
    assert jobs == [] and cat == "UNSUPPORTED" and raw == 0


# 8-13. Shared-extractor contract through the production adapter
def test_shared_extractor_contract_fields():
    src = _seeded()["builtin.com"]
    with patch.object(poc, "fetch_page", return_value=_ok_fetch(CARD_HTML)):
        jobs, cat, _, _ = ad.scrapling_http_adapter(src)
    assert cat == "SUCCESS"
    by_url = {j["url"]: j for j in jobs}
    j1 = by_url["https://builtin.com/job/audio-engineer/11131155"]
    assert j1["title"] == "Audio Engineer"
    assert j1["company"] == "SciPlay"
    assert j1["location"] == "Cedar Falls, IA, USA"
    assert "slot-machine" in j1["jd_text"]
    assert j1["source"] == "builtin.com"
    # nav duplicate collapsed, browse link never a job
    assert len(jobs) == 2
    assert all("/job/" in j["url"] for j in jobs)


# 14-16. Gate / canonical / duplicates
def test_gate_and_canonical_and_dedup():
    src = _seeded()["builtin.com"]
    with patch.object(poc, "fetch_page", return_value=_ok_fetch(CARD_HTML)):
        jobs, _, _, _ = ad.scrapling_http_adapter(src)
    passing, nonjob = filter_listings(jobs)
    assert len(passing) == 2 and nonjob == []
    assert all(classify_listing(j)[0] == "JOB" for j in passing)
    ids = [compute_canonical_id(j["title"], j["company"], j["location"], j["url"]) for j in passing]
    assert len(set(ids)) == 2
    # repeat observation -> identical canonical ids (no multiplication)
    with patch.object(poc, "fetch_page", return_value=_ok_fetch(CARD_HTML)):
        jobs2, _, _, _ = ad.scrapling_http_adapter(src)
    ids2 = [compute_canonical_id(j["title"], j["company"], j["location"], j["url"]) for j in jobs2]
    assert sorted(ids2) == sorted(ids)


# 18. Source-test endpoint with the new mode
def _client():
    from ui.app import app
    app.config["TESTING"] = True
    return app.test_client()


def test_endpoint_reports_scrapling_direct():
    c = _client()
    jobs = [_job()]
    ret = (jobs, "SUCCESS", None, "SCRAPLING_HTTP", False, None, 2, [])
    with patch("core.services.job_source_adapters.dispatch_with_policy", return_value=ret):
        resp = c.post("/api/job-sources/builtin-builtin-com/test")
    assert resp.status_code == 200
    r = resp.json["result"]
    assert r["mode"] == "SCRAPLING_HTTP"
    assert r["mode_label"] == "Scraping HTTP"
    assert r["adapter"] == "ScraplingHTTPAdapter"
    assert r["fallback_used"] is False
    assert r["primary_failure"] is None
    assert r["primary_mode"] == "SCRAPLING_HTTP"
    assert r["failure_category"] == "SUCCESS"


def test_endpoint_reports_scrapling_fallback():
    c = _client()
    jobs = [_job("Fallback Role", "https://builtin.com/job/fallback/9")]
    ret = (jobs, "SUCCESS", None, "SEARCH", True, "TIMEOUT", 10, [])
    with patch("core.services.job_source_adapters.dispatch_with_policy", return_value=ret):
        resp = c.post("/api/job-sources/builtin-builtin-com/test")
    assert resp.status_code == 200
    r = resp.json["result"]
    assert r["mode"] == "SEARCH"
    assert r["fallback_used"] is True
    assert r["primary_failure"] == "TIMEOUT"


# 19. No production DB writes in unit tests (get_db blocked by fixture)
def test_no_db_writes():
    src = _seeded()["builtin.com"]
    with patch.object(poc, "fetch_page", return_value=_ok_fetch(CARD_HTML)):
        with patch.object(ad, "search_adapter", side_effect=AssertionError("SEARCH invoked")):
            res = ad.dispatch_with_policy(src, {}, None)
    assert res[1] == "SUCCESS" and res[3] == "SCRAPLING_HTTP"


# 20. Other sources unchanged (Phase 27: ycombinator also graduated)
def test_other_eleven_sources_unchanged():
    seeded = _seeded()
    assert len(seeded) == 12
    search_hosts = ("linkedin.com", "wellfound.com", "indeed.com",
                    "dice.com", "glassdoor.com", "naukri.com", "arc.dev")
    for host in search_hosts:
        s = seeded[host]
        assert (s.source_type, s.adapter, s.primary_mode, s.direct_fetch_allowed) == \
            ("search", "SearchAdapter", "SEARCH", False), host
    assert seeded["weworkremotely.com"].primary_mode == "RSS"
    assert seeded["remoteok.com"].primary_mode == "JSON"
    assert seeded["remotive.com"].primary_mode == "JSON"
    assert seeded["builtin.com"].primary_mode == "SCRAPLING_HTTP"
    assert seeded["ycombinator.com"].primary_mode == "SCRAPLING_HTTP"
    for host in search_hosts + ("weworkremotely.com", "remoteok.com", "remotive.com", "builtin.com", "ycombinator.com"):
        assert seeded[host].enabled is True, host
