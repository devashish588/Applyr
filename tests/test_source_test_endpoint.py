"""
Phase 18C — source test endpoint (`POST /api/job-sources/<id>/test`) contract.

Proves the endpoint consumes the current 8-value dispatch_with_policy contract
truthfully for direct RSS/JSON success, SEARCH fallback, and failures.
Dispatcher is mocked; _http_get is mocked where the real dispatcher runs.
No production network calls.
"""
import pytest
from unittest.mock import patch

from core.services.job_source_service import get_job_source_service, reset_job_source_service
from core.services import job_source_adapters as ad


@pytest.fixture(autouse=True)
def isolate_service(tmp_path, monkeypatch):
    # ui.app must be imported BEFORE patching (module-level init needs get_db).
    import ui.app

    def _blocked(*a, **k):
        raise RuntimeError("test isolation: production get_db() is blocked")
    monkeypatch.setattr("db.db_client.get_db", _blocked)
    monkeypatch.setattr(ui.app, "get_db", _blocked)
    reset_job_source_service()
    yield
    reset_job_source_service()


def _client():
    from ui.app import app
    app.config["TESTING"] = True
    return app.test_client()


def _sid(host):
    return {s.host: s.id for s in get_job_source_service().list_sources()}[host]


def _job(title="Senior Backend Engineer", host="remoteok.com", url="https://remoteok.com/remote-jobs/1-x"):
    return {"title": title, "company": "Acme", "url": url, "source": host,
            "location": "Remote", "type": "fulltime", "hr_email": None,
            "description_snippet": "Build APIs with Python and Postgres at scale.",
            "jd_text": "Build APIs with Python and Postgres at scale.", "required_skills": []}


def test_endpoint_handles_8_tuple_rss_success():
    c = _client()
    jobs = [_job("Senior Backend Engineer", "weworkremotely.com",
                 "https://weworkremotely.com/remote-jobs/1-x")]
    ret = (jobs, "SUCCESS", None, "RSS", False, None, 5,
           [{"provider": "n/a", "attempts": 0, "final_category": "SUCCESS"}])
    with patch("core.services.job_source_adapters.dispatch_with_policy", return_value=ret):
        resp = c.post(f"/api/job-sources/{_sid('weworkremotely.com')}/test")
    assert resp.status_code == 200
    r = resp.json["result"]
    assert r["mode"] == "RSS"
    assert r["mode_label"] == "RSS feed"
    assert r["adapter"] == "RSSAdapter"
    assert r["fallback_used"] is False
    assert r["primary_failure"] is None
    assert r["failure_category"] == "SUCCESS"
    assert r["jobs_found"] == 1
    assert r["provider_raw_count"] == 5
    assert r["provider_attempts"] == [{"provider": "n/a", "attempts": 0, "final_category": "SUCCESS"}]
    assert r["status"] == "success"


def test_endpoint_handles_8_tuple_json_success():
    c = _client()
    jobs = [_job()]
    ret = (jobs, "SUCCESS", None, "JSON", False, None, 25, [])
    with patch("core.services.job_source_adapters.dispatch_with_policy", return_value=ret):
        resp = c.post(f"/api/job-sources/{_sid('remoteok.com')}/test")
    assert resp.status_code == 200
    r = resp.json["result"]
    assert r["mode"] == "JSON"
    assert r["mode_label"] == "JSON/API"
    assert r["adapter"] == "JSONAdapter"
    assert r["fallback_used"] is False
    assert r["failure_category"] == "SUCCESS"
    assert r["jobs_normalized"] == 1  # gate passes the genuine posting
    assert r["non_job_filtered"] == 0


def test_endpoint_fallback_reports_search_and_preserves_failure():
    c = _client()
    jobs = [_job("T", "remotive.com", "https://remotive.com/remote-jobs/9-x")]
    ret = (jobs, "SUCCESS", None, "SEARCH", True, "ROBOTS_DISALLOWED", 10, [])
    with patch("core.services.job_source_adapters.dispatch_with_policy", return_value=ret):
        resp = c.post(f"/api/job-sources/{_sid('remotive.com')}/test")
    assert resp.status_code == 200
    r = resp.json["result"]
    assert r["mode"] == "SEARCH"
    assert r["adapter"] == "SearchAdapter"
    assert r["fallback_used"] is True
    assert r["primary_failure"] == "ROBOTS_DISALLOWED"  # original failure not hidden
    assert r["primary_mode"] == "JSON"  # configured mode still visible
    assert r["failure_category"] == "SUCCESS"


def test_endpoint_failure_stays_truthful_no_unpacking_unknown():
    c = _client()
    ret = ([], "PROVIDER_ERROR", "All providers failed", "JSON", False, None, 0, [])
    with patch("core.services.job_source_adapters.dispatch_with_policy", return_value=ret):
        resp = c.post(f"/api/job-sources/{_sid('remoteok.com')}/test")
    assert resp.status_code == 200
    r = resp.json["result"]
    assert r["failure_category"] == "PROVIDER_ERROR"  # not UNKNOWN-from-unpacking
    assert r["error"] == "All providers failed"
    assert r["status"] == "failed"
    assert r["mode"] == "JSON"


def test_endpoint_legacy_7_tuple_still_handled():
    c = _client()
    jobs = [_job()]
    ret = (jobs, "SUCCESS", None, "JSON", False, None, 25)  # pre-attempts shape
    with patch("core.services.job_source_adapters.dispatch_with_policy", return_value=ret):
        resp = c.post(f"/api/job-sources/{_sid('remoteok.com')}/test")
    assert resp.status_code == 200
    r = resp.json["result"]
    assert r["failure_category"] == "SUCCESS"
    assert r["mode"] == "JSON"
    assert r["provider_attempts"] == []


def test_endpoint_real_dispatcher_rss_success_no_network():
    # End-to-end shape handling with the REAL dispatch_with_policy; only HTTP mocked.
    from tests.test_direct_feeds import WWR_RSS
    c = _client()
    with patch.object(ad, "_http_get", return_value=(200, WWR_RSS, None)):
        resp = c.post(f"/api/job-sources/{_sid('weworkremotely.com')}/test")
    assert resp.status_code == 200
    r = resp.json["result"]
    assert r["failure_category"] == "SUCCESS", r.get("error")
    assert r["mode"] == "RSS"
    assert r["fallback_used"] is False
    assert r["jobs_found"] == 2
    assert r["provider_raw_count"] == 2
    assert len(r["sample"]) == 2
