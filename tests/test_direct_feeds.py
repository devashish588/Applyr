"""
Phase 18 — Direct RSS/JSON acquisition (WeWorkRemotely, RemoteOK, Remotive).

Mocked HTTP only (patch _http_get) — no external network required.
Proves, per source: adapter selection, valid/empty/malformed handling, contract
shape; plus shared guarantees: gate/canonical compatibility, no duplicate
multiplication, telemetry fields, and no SEARCH/Tavily invocation.
"""
import pytest
from unittest.mock import patch

from core.services.job_source_service import get_job_source_service, reset_job_source_service
from core.services import job_source_adapters as ad
from core.services.job_listing_gate import filter_listings
from core.services.job_canonical_service import compute_canonical_id

try:
    import feedparser  # noqa: F401
    HAS_FEEDPARSER = True
except ImportError:
    HAS_FEEDPARSER = False


@pytest.fixture(autouse=True)
def isolate_service(tmp_path, monkeypatch):
    # Fail closed: registry tests must never touch production Neon.
    # (Same pattern as tests/test_multi_source.py.)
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


# --- Canned payloads (no network) ---

WWR_RSS = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
<title>We Work Remotely</title>
<link>https://weworkremotely.com</link>
<item>
<title>Senior Backend Engineer</title>
<link>https://weworkremotely.com/remote-jobs/12345-senior-backend-engineer</link>
<description><![CDATA[<p>Build APIs with Python and Postgres. Remote worldwide, full-time role with on-call rotation.</p>]]></description>
<pubDate>Mon, 01 Sep 2026 10:00:00 GMT</pubDate>
</item>
<item>
<title>DevOps Specialist</title>
<link>https://weworkremotely.com/remote-jobs/12346-devops-specialist</link>
<description><![CDATA[<p>Own AWS infrastructure and CI pipelines. Remote worldwide, full-time role with deploy automation.</p>]]></description>
<pubDate>Tue, 02 Sep 2026 10:00:00 GMT</pubDate>
</item>
</channel></rss>"""

WWR_RSS_EMPTY = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel>
<title>We Work Remotely</title>
<link>https://weworkremotely.com</link>
</channel></rss>"""

WWR_RSS_MALFORMED = "<<< not xml at all {{{"

REMOTEOK_JSON = """[
 {"id": 111, "slug": "111-senior-backend-engineer", "date": "2026-09-01",
  "company": "Acme Corp", "position": "Senior Backend Engineer",
  "tags": ["python", "postgres"], "description": "<p>Build APIs with <b>Python</b> and Postgres at scale.</p>",
  "location": "Worldwide", "salary_min": 120000, "salary_max": 160000,
  "apply_url": "https://remoteok.com/remote-jobs/111-senior-backend-engineer",
  "url": "https://remoteok.com/remote-jobs/111-senior-backend-engineer"},
 {"id": 112, "slug": "112-devops-engineer", "date": "2026-09-02",
  "company": "Beta LLC", "position": "DevOps Engineer",
  "tags": ["aws"], "description": "<p>Own cloud infrastructure and release automation pipelines.</p>",
  "location": "Worldwide", "salary_min": null, "salary_max": null,
  "apply_url": "/remote-jobs/112-devops-engineer",
  "url": "/remote-jobs/112-devops-engineer"}
]"""

REMOTIVE_JSON = """{"job-count": 2, "jobs": [
 {"id": 1, "url": "https://remotive.com/remote-jobs/1-backend-engineer",
  "title": "Backend Engineer", "company_name": "Gamma Inc",
  "category": "Software Development", "job_type": "full_time",
  "publication_date": "2026-09-01T10:00:00",
  "candidate_required_location": "Worldwide", "salary": "$120k-$150k",
  "description": "<p>Python backend role with API ownership and mentoring duties.</p>"},
 {"id": 2, "url": "https://remotive.com/remote-jobs/2-frontend-engineer",
  "title": "Frontend Engineer", "company_name": "Delta Co",
  "category": "Software Development", "job_type": "full_time",
  "publication_date": "2026-09-02T10:00:00",
  "candidate_required_location": "USA Only", "salary": "",
  "description": "<p>React frontend role building dashboards and design systems.</p>"}
]}"""

CONTRACT_KEYS = {"title", "company", "url", "source", "location", "type",
                 "hr_email", "description_snippet", "jd_text", "required_skills"}

# Live RemoteOK shape (evidence: publisher API note + independent client code
# mirroring the keys exactly, July 2026): element [0] is a legal/attribution
# notice {"legal", "last_updated"}; jobs carry id/slug/position/company/
# company_logo/tags/description/location/salary_min/salary_max/date/epoch/
# url/apply_url/logo. ids and salaries may be numbers or numeric strings.
REMOTEOK_LIVE = """[
 {"legal": "All job data copyright Remote OK. Backlink to https://remoteok.com required.", "last_updated": 1755900000},
 {"id": 1135010, "slug": "1135010-senior-backend-engineer", "date": "2026-09-10T10:00:00+00:00",
  "epoch": 1757498400, "company": "Acme Corp", "company_logo": "", "position": "Senior Backend Engineer",
  "tags": ["python", "postgres"], "logo": "",
  "description": "<p>Build APIs with <b>Python</b> and Postgres at scale.</p>",
  "location": "Worldwide", "salary_min": 120000, "salary_max": 160000,
  "url": "https://remoteok.com/remote-jobs/1135010-senior-backend-engineer",
  "apply_url": "https://remoteok.com/remote-jobs/1135010-senior-backend-engineer"},
 {"id": "1135011", "slug": "1135011-devops-engineer", "date": "2026-09-09",
  "epoch": 1757412000, "company": "Beta LLC", "position": "DevOps Engineer",
  "tags": ["aws"], "description": "Own cloud infrastructure and release automation.",
  "location": "", "salary_min": "", "salary_max": null,
  "url": "/remote-jobs/1135011-devops-engineer", "apply_url": "/remote-jobs/1135011-devops-engineer"}
]"""

REMOTEOK_NOTICE_ONLY = """[
 {"legal": "All job data copyright Remote OK. Backlink to https://remoteok.com required.", "last_updated": 1755900000}
]"""


def _assert_contract(jobs, host):
    assert jobs, "expected jobs"
    for j in jobs:
        assert CONTRACT_KEYS.issubset(set(j.keys())), f"contract keys missing: {CONTRACT_KEYS - set(j.keys())}"
        assert j["source"] == host
        assert str(j["url"]).startswith("http")


# ================= WeWorkRemotely -> RSS =================

def test_wwr_seed_selects_rss():
    s = _seeded()["weworkremotely.com"]
    assert s.url == "https://weworkremotely.com/remote-jobs.rss"
    assert s.source_type == "rss"
    assert s.adapter == "RSSAdapter"
    assert s.source_role == "AGGREGATOR"
    assert s.primary_mode == "RSS"
    assert s.direct_fetch_allowed is True
    assert s.enabled is True


def test_wwr_valid_rss_produces_jobs():
    src = _seeded()["weworkremotely.com"]
    with patch.object(ad, "_http_get", return_value=(200, WWR_RSS, None)):
        jobs, cat, err, provider_raw = ad.rss_adapter(src)
    assert cat == "SUCCESS", err
    assert err is None
    assert provider_raw == 2
    assert len(jobs) == 2
    _assert_contract(jobs, "weworkremotely.com")
    assert jobs[0]["title"] == "Senior Backend Engineer"
    assert "Python" in jobs[0]["jd_text"]


def test_wwr_malformed_rss_is_parser_error():
    src = _seeded()["weworkremotely.com"]
    with patch.object(ad, "_http_get", return_value=(200, WWR_RSS_MALFORMED, None)):
        jobs, cat, err, provider_raw = ad.rss_adapter(src)
    assert jobs == []
    assert cat == "PARSER_ERROR"
    assert provider_raw == 0


def test_wwr_empty_rss_is_not_success():
    # Empty-but-valid feed must never report SUCCESS; exact category depends on
    # the installed parser stack (feedparser NOT in requirements -> regex path).
    src = _seeded()["weworkremotely.com"]
    with patch.object(ad, "_http_get", return_value=(200, WWR_RSS_EMPTY, None)):
        jobs, cat, err, provider_raw = ad.rss_adapter(src)
    assert jobs == []
    assert provider_raw == 0
    if HAS_FEEDPARSER:
        assert cat == "NO_RESULTS"  # distinct from parser failure
    else:
        assert cat == "PARSER_ERROR"  # regex fallback documents 0 items as such
    assert cat != "SUCCESS"


# ================= RemoteOK -> JSON =================

def test_remoteok_seed_selects_json():
    s = _seeded()["remoteok.com"]
    assert s.url == "https://remoteok.com/api"
    assert s.source_type == "json"
    assert s.adapter == "JSONAdapter"
    assert s.source_role == "AGGREGATOR"
    assert s.primary_mode == "JSON"
    assert s.direct_fetch_allowed is True
    assert s.enabled is True


def test_remoteok_valid_payload_produces_jobs():
    src = _seeded()["remoteok.com"]
    with patch.object(ad, "_http_get", return_value=(200, REMOTEOK_JSON, None)):
        jobs, cat, err, provider_raw = ad.json_adapter(src)
    assert cat == "SUCCESS", err
    assert provider_raw == 2
    assert len(jobs) == 2
    _assert_contract(jobs, "remoteok.com")
    # title comes from RemoteOK's `position` key
    assert jobs[0]["title"] == "Senior Backend Engineer"
    assert jobs[0]["company"] == "Acme Corp"
    assert jobs[0]["url"] == "https://remoteok.com/remote-jobs/111-senior-backend-engineer"
    # HTML stripped from description
    assert "<" not in jobs[0]["jd_text"]
    assert "Python" in jobs[0]["jd_text"]
    assert jobs[0]["location"] == "Worldwide"


def test_remoteok_relative_url_resolved_absolute():
    src = _seeded()["remoteok.com"]
    with patch.object(ad, "_http_get", return_value=(200, REMOTEOK_JSON, None)):
        jobs, cat, err, provider_raw = ad.json_adapter(src)
    assert cat == "SUCCESS"
    assert jobs[1]["url"] == "https://remoteok.com/remote-jobs/112-devops-engineer"


def test_remoteok_empty_payload_is_no_results():
    src = _seeded()["remoteok.com"]
    with patch.object(ad, "_http_get", return_value=(200, "[]", None)):
        jobs, cat, err, provider_raw = ad.json_adapter(src)
    assert jobs == []
    assert cat == "NO_RESULTS"
    assert provider_raw == 0
    assert cat != "SUCCESS"


def test_remoteok_malformed_payload_is_parser_error():
    src = _seeded()["remoteok.com"]
    with patch.object(ad, "_http_get", return_value=(200, "{oops", None)):
        jobs, cat, err, provider_raw = ad.json_adapter(src)
    assert jobs == []
    assert cat == "PARSER_ERROR"
    assert provider_raw == 0


# ================= Remotive -> JSON =================

def test_remotive_seed_selects_json():
    s = _seeded()["remotive.com"]
    assert s.url == "https://remotive.com/api/remote-jobs"
    assert s.source_type == "json"
    assert s.adapter == "JSONAdapter"
    assert s.source_role == "FEED"
    assert s.primary_mode == "JSON"
    assert s.direct_fetch_allowed is True
    assert s.enabled is True


def test_remotive_valid_payload_produces_jobs():
    src = _seeded()["remotive.com"]
    with patch.object(ad, "_http_get", return_value=(200, REMOTIVE_JSON, None)):
        jobs, cat, err, provider_raw = ad.json_adapter(src)
    assert cat == "SUCCESS", err
    assert provider_raw == 2
    assert len(jobs) == 2
    _assert_contract(jobs, "remotive.com")
    assert jobs[0]["title"] == "Backend Engineer"
    assert jobs[0]["company"] == "Gamma Inc"  # from company_name
    assert jobs[0]["url"] == "https://remotive.com/remote-jobs/1-backend-engineer"
    assert jobs[0]["location"] == "Worldwide"  # from candidate_required_location
    assert jobs[1]["location"] == "USA Only"
    assert "<" not in jobs[0]["jd_text"]


def test_remotive_empty_payload_is_no_results():
    src = _seeded()["remotive.com"]
    with patch.object(ad, "_http_get", return_value=(200, '{"job-count": 0, "jobs": []}', None)):
        jobs, cat, err, provider_raw = ad.json_adapter(src)
    assert jobs == []
    assert cat == "NO_RESULTS"
    assert provider_raw == 0


def test_remotive_malformed_payload_is_parser_error():
    src = _seeded()["remotive.com"]
    with patch.object(ad, "_http_get", return_value=(200, "not json", None)):
        jobs, cat, err, provider_raw = ad.json_adapter(src)
    assert jobs == []
    assert cat == "PARSER_ERROR"
    assert provider_raw == 0


# ================= RemoteOK live shape (Phase 18C) =================

def test_remoteok_live_shape_maps_jobs_and_skips_notice():
    src = _seeded()["remoteok.com"]
    with patch.object(ad, "_http_get", return_value=(200, REMOTEOK_LIVE, None)):
        jobs, cat, err, provider_raw = ad.json_adapter(src)
    assert cat == "SUCCESS", err
    assert provider_raw == 3  # raw entries include the notice (truthful raw count)
    assert len(jobs) == 2  # notice never becomes a job
    _assert_contract(jobs, "remoteok.com")
    assert jobs[0]["title"] == "Senior Backend Engineer"
    assert jobs[0]["company"] == "Acme Corp"
    assert jobs[0]["url"] == "https://remoteok.com/remote-jobs/1135010-senior-backend-engineer"
    assert jobs[0]["location"] == "Worldwide"
    assert "<" not in jobs[0]["jd_text"]  # existing HTML stripping reused
    assert "Python" in jobs[0]["jd_text"]


def test_remoteok_live_shape_no_unknown_role():
    src = _seeded()["remoteok.com"]
    with patch.object(ad, "_http_get", return_value=(200, REMOTEOK_LIVE, None)):
        jobs, cat, _, _ = ad.json_adapter(src)
    assert cat == "SUCCESS"
    assert all(j["title"] != "Unknown Role" for j in jobs)
    assert all(j["url"] != src.url for j in jobs)  # no feed-URL fallbacks


def test_remoteok_live_shape_relative_url_and_defaults():
    src = _seeded()["remoteok.com"]
    with patch.object(ad, "_http_get", return_value=(200, REMOTEOK_LIVE, None)):
        jobs, cat, _, _ = ad.json_adapter(src)
    assert cat == "SUCCESS"
    assert jobs[1]["title"] == "DevOps Engineer"
    assert jobs[1]["url"] == "https://remoteok.com/remote-jobs/1135011-devops-engineer"
    assert jobs[1]["location"] == "Remote"  # empty location -> safe default, not fabricated


def test_remoteok_notice_only_is_no_results():
    src = _seeded()["remoteok.com"]
    with patch.object(ad, "_http_get", return_value=(200, REMOTEOK_NOTICE_ONLY, None)):
        jobs, cat, err, provider_raw = ad.json_adapter(src)
    assert jobs == []
    assert cat == "NO_RESULTS"
    assert provider_raw == 0


def test_notice_skip_scoped_to_remoteok():
    # A legal-shaped dict on any OTHER host keeps the pre-existing generic
    # behavior (default job) — the hook must not change other JSON sources.
    from core.services.job_source_service import JobSource, _now
    other = JobSource(id="test-other", name="Other", url="https://other.example/api",
                      host="other.example", enabled=True, source_type="json",
                      adapter="JSONAdapter", created_at=_now(), updated_at=_now())
    with patch.object(ad, "_http_get", return_value=(200, REMOTEOK_NOTICE_ONLY, None)):
        jobs, cat, _, _ = ad.json_adapter(other)
    assert cat == "SUCCESS"
    assert len(jobs) == 1 and jobs[0]["title"] == "Unknown Role"


# ================= Robots refusal is respected (WWR / Remotive) =================

def test_robots_refusal_respected_no_bypass():
    src = _seeded()["weworkremotely.com"]
    with patch.object(ad, "_robots_allowed", return_value=False):
        jobs, cat, err, provider_raw = ad.rss_adapter(src)
    assert jobs == []
    assert cat == "ROBOTS_DISALLOWED"
    assert provider_raw == 0


def test_robots_refusal_falls_back_truthfully():
    src = _seeded()["remotive.com"]
    fb_jobs = [{"title": "T", "company": "C", "url": "https://remotive.com/remote-jobs/9-x",
                "source": src.host, "location": "Remote", "type": "fulltime", "hr_email": None,
                "description_snippet": "x" * 100, "jd_text": "x" * 100, "required_skills": []}]
    with patch.object(ad, "_http_get", return_value=(0, "", "ROBOTS_DISALLOWED")):
        with patch.object(ad, "search_adapter", return_value=(fb_jobs, "SUCCESS", None, 10, [])):
            res = ad.dispatch_with_policy(src, {}, None)
    assert len(res) == 8
    jobs, cat, err, actual_mode, fallback_used, primary_failure, provider_raw, attempts = res
    assert cat == "SUCCESS"
    assert actual_mode == "SEARCH"
    assert fallback_used is True
    assert primary_failure == "ROBOTS_DISALLOWED"
    assert provider_raw == 10


def test_scrapling_poc_isolation():
    # Phase 21: scrapling is installed as a POC-only dependency; production
    # reuses the single POC extractor via import (no duplicate implementation).
    import importlib.util
    from pathlib import Path
    assert importlib.util.find_spec("scrapling") is not None
    req = Path("requirements.txt").read_text(encoding="utf-8", errors="replace")
    assert "scrapling[fetchers]" in req.lower()
    # Exactly one authoritative BuiltIn extraction implementation (Step 8).
    hits = []
    for rel in ("core/services/scrapling_poc.py", "core/services/job_source_adapters.py"):
        src = Path(rel).read_text(encoding="utf-8", errors="replace")
        hits.append(src.count("def extract_builtin_card("))
    assert hits == [1, 0], hits
    # Production adapter reuses it via import, not a copy.
    prod = Path("core/services/job_source_adapters.py").read_text(encoding="utf-8", errors="replace")
    assert "from core.services import scrapling_poc" in prod
    # Orchestrator/service stay free of direct scrapling imports.
    for rel in ("core/services/job_source_service.py", "pipeline/orchestrator.py"):
        src = Path(rel).read_text(encoding="utf-8", errors="replace")
        assert "import scrapling" not in src and "from scrapling" not in src, rel


# ================= Shared guarantees =================

def test_other_nine_sources_unchanged():
    # Phase 27: builtin.com + ycombinator.com graduated to SCRAPLING_HTTP;
    # remaining SEARCH hosts are unchanged.
    seeded = _seeded()
    assert len(seeded) == 12
    for host in ("linkedin.com", "wellfound.com", "indeed.com",
                 "dice.com", "glassdoor.com", "naukri.com", "arc.dev"):
        s = seeded[host]
        assert s.source_type == "search", host
        assert s.adapter == "SearchAdapter", host
        assert s.primary_mode == "SEARCH", host
        assert s.direct_fetch_allowed is False, host
        assert s.enabled is True, host
    assert seeded["builtin.com"].primary_mode == "SCRAPLING_HTTP"
    assert seeded["ycombinator.com"].primary_mode == "SCRAPLING_HTTP"


def test_dispatch_routes_direct_and_never_search():
    seeded = _seeded()
    bodies = {
        "weworkremotely.com": (WWR_RSS, "RSS"),
        "remoteok.com": (REMOTEOK_JSON, "JSON"),
        "remotive.com": (REMOTIVE_JSON, "JSON"),
    }
    for host, (body, mode) in bodies.items():
        src = seeded[host]
        with patch.object(ad, "_http_get", return_value=(200, body, None)):
            # Tavily path must not be reachable for these sources: fail loudly if called.
            with patch.object(ad, "search_adapter", side_effect=AssertionError("SEARCH/Tavily invoked")):
                res = ad.dispatch_with_policy(src, {}, None)
        assert len(res) == 8
        jobs, cat, err, actual_mode, fallback_used, primary_failure, provider_raw, attempts = res
        assert cat == "SUCCESS", (host, err)
        assert actual_mode == mode, host
        assert fallback_used is False, host
        assert primary_failure is None, host
        assert provider_raw == 2, host
        assert len(jobs) == 2, host
        assert attempts == []


def test_gate_receives_same_contract():
    seeded = _seeded()
    bodies = {"weworkremotely.com": WWR_RSS, "remoteok.com": REMOTEOK_JSON, "remotive.com": REMOTIVE_JSON}
    for host, body in bodies.items():
        src = seeded[host]
        with patch.object(ad, "_http_get", return_value=(200, body, None)):
            jobs, cat, _, _, _ = ad.dispatch(src, {}, None)
        assert cat == "SUCCESS"
        passing, nonjob = filter_listings(jobs)
        # Canned fixtures are genuine postings: gate must not drop them.
        assert len(passing) == len(jobs) == 2, (host, [r for _, r in nonjob])
        assert nonjob == []


def test_canonical_identity_stable_no_multiplication():
    seeded = _seeded()
    with patch.object(ad, "_http_get", return_value=(200, REMOTEOK_JSON, None)):
        jobs, cat, _, _, _ = ad.dispatch(seeded["remoteok.com"], {}, None)
    assert cat == "SUCCESS"
    ids = [compute_canonical_id(j["title"], j["company"], j["location"], j["url"]) for j in jobs]
    assert len(set(ids)) == len(ids) == 2  # duplicates do not multiply
    # Same observation twice -> same canonical id (dedup key stable)
    again = compute_canonical_id(jobs[0]["title"], jobs[0]["company"], jobs[0]["location"], jobs[0]["url"])
    assert again == ids[0]
