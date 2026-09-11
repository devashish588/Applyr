"""
Phase 19 — Scrapling HTTP POC tests (builtin / dice / ycombinator).

All fixtures are synthetic representative patterns (documented public URL
shapes + schema.org/Next.js conventions), NOT scraped copies. No external
requests: Fetcher and robots checks are mocked. No production DB access.
"""
import json

import pytest
from unittest.mock import patch, MagicMock

from core.services import scrapling_poc as poc
from core.services.job_listing_gate import filter_listings
from core.services.job_canonical_service import compute_canonical_id


# --- Synthetic fixtures (representative patterns only) ---

BUILTIN_HTML = """<html><head><title>Built In Jobs</title>
<script type="application/ld+json">
[{"@type": "JobPosting", "title": "Senior Backend Engineer",
  "hiringOrganization": {"@type": "Organization", "name": "Acme Corp"},
  "jobLocation": {"@type": "Place", "address": {"addressLocality": "Chicago", "addressRegion": "IL"}},
  "url": "https://builtin.com/job/senior-backend-engineer/10451551",
  "description": "<p>Build APIs with <b>Python</b> at scale. Full-time role.</p>"},
 {"@type": "JobPosting", "title": "DevOps Engineer",
  "hiringOrganization": "Beta LLC",
  "jobLocation": "Remote",
  "url": "/job/devops-engineer/10451552",
  "description": "Own cloud infrastructure and release automation pipelines."}]
</script></head>
<body>
<a href="/job/data-scientist/10451553">Data Scientist, Product Analytics</a>
<a href="/jobs">Browse all jobs</a>
<a rel="next" href="/jobs?page=2">Next</a>
</body></html>"""

DICE_HTML = """<html><head><title>Dice Jobs</title>
<script type="application/ld+json">
{"@context": "https://schema.org", "@type": "JobPosting", "title": "Security Engineer",
 "hiringOrganization": {"name": "Gamma Inc"},
 "jobLocation": {"address": {"addressLocality": "Austin", "addressRegion": "TX"}},
 "url": "https://www.dice.com/job-detail/da504327-fea1-464a-981d-cc66d531672a",
 "description": "<p>Own application security reviews and threat modeling work.</p>"}
</script></head>
<body>
<a href="/job-detail/9f8e7d6c-5b4a-3c2d-1e0f-a9b8c7d6e5f4">Platform Engineer, Cloud</a>
</body></html>"""

YC_HTML = """<html><head><title>YC Jobs</title></head><body>
<script id="__NEXT_DATA__" type="application/json">
{"props": {"pageProps": {"jobs": [
  {"title": "Founding Engineer", "company": {"name": "Zatanna", "slug": "zatanna"},
   "location": ["San Francisco, CA, US"], "url": "/companies/zatanna/jobs/founding-engineer-1",
   "description": "Build agent-first APIs with Python and TypeScript daily."},
  {"title": "Designer", "companyName": "Finic",
   "url": "https://www.workatastartup.com/jobs/83169",
   "description": "Own product design end to end across web and mobile."}]}}}
</script>
<a href="/companies/zatanna">Zatanna</a>
</body></html>"""

PLAIN_HTML = "<html><head><title>Nothing here</title></head><body><p>hello world, no jobs on this page at all, just some text to exceed eighty characters total length.</p></body></html>"

MALFORMED = "<<< not html at all {{{"

CONTRACT_KEYS = {"title", "company", "url", "source", "location", "type",
                 "hr_email", "description_snippet", "jd_text", "required_skills"}


def _contract_ok(jobs, host):
    assert jobs
    for j in jobs:
        assert CONTRACT_KEYS.issubset(set(j.keys()))
        assert j["source"] == host
        assert str(j["url"]).lower().startswith(("http://", "https://"))


# 1-3. Per-source fixtures -> candidates
def test_builtin_fixture_produces_candidates():
    jobs, info = poc.parse_page("builtin.com", BUILTIN_HTML, "https://builtin.com/jobs")
    assert info["strategy"] == "extract_jsonld"
    assert len(jobs) == 2
    _contract_ok(jobs, "builtin.com")
    assert jobs[0]["title"] == "Senior Backend Engineer"
    assert jobs[0]["company"] == "Acme Corp"
    assert jobs[0]["location"] == "Chicago, IL"
    assert jobs[0]["url"] == "https://builtin.com/job/senior-backend-engineer/10451551"
    assert "<" not in jobs[0]["jd_text"] and "Python" in jobs[0]["jd_text"]
    # root-relative job URL resolved absolute
    assert jobs[1]["url"] == "https://builtin.com/job/devops-engineer/10451552"
    assert jobs[1]["company"] == "Beta LLC"  # string-form hiringOrganization


def test_dice_fixture_produces_candidates():
    jobs, info = poc.parse_page("dice.com", DICE_HTML, "https://www.dice.com/jobs?q=x")
    assert info["strategy"] == "extract_jsonld"
    assert len(jobs) == 1
    _contract_ok(jobs, "dice.com")
    assert jobs[0]["title"] == "Security Engineer"
    assert jobs[0]["company"] == "Gamma Inc"
    assert jobs[0]["location"] == "Austin, TX"
    assert jobs[0]["url"].startswith("https://www.dice.com/job-detail/")


def test_yc_fixture_produces_candidates():
    jobs, info = poc.parse_page("ycombinator.com", YC_HTML, "https://www.ycombinator.com/jobs/role/software-engineer")
    assert info["strategy"] == "extract_next_data"
    assert len(jobs) == 2
    _contract_ok(jobs, "ycombinator.com")
    assert jobs[0]["title"] == "Founding Engineer"
    assert jobs[0]["company"] == "Zatanna"
    assert jobs[0]["url"] == "https://www.ycombinator.com/companies/zatanna/jobs/founding-engineer-1"
    assert jobs[1]["company"] == "Finic"  # companyName alias


# 4-7. Degraded inputs
def test_malformed_html_no_candidates_no_crash():
    jobs, info = poc.parse_page("builtin.com", MALFORMED, "https://builtin.com/jobs")
    assert jobs == []
    assert info["strategy"] == "none"


def test_missing_selectors_no_candidates():
    jobs, info = poc.parse_page("dice.com", PLAIN_HTML, "https://www.dice.com/jobs")
    assert jobs == []
    assert info["strategy"] == "none"


def test_invalid_url_not_fetched():
    res = poc.run_poc("not a host !!")
    assert res["fetched"] is False
    assert res["failure_category"] in ("UNSUPPORTED", "ROBOTS_DISALLOWED")
    assert res["requests"] == 0


def test_empty_page_no_results():
    with patch.object(poc, "_robots_allowed", return_value=True):
        with patch.object(poc.Fetcher, "get", return_value=MagicMock(status=200, body=b"<html><body>hi</body></html>")):
            res = poc.run_poc("builtin.com")
    assert res["fetched"] is False
    assert res["failure_category"] in ("NO_RESULTS", "HTTP_ERROR")


# 8-9. Policy + transport failures (mocked, no network)
def test_robots_rejection_not_fetched():
    with patch.object(poc, "_robots_allowed", return_value=False):
        res = poc.fetch_page("https://builtin.com/jobs")
    assert res["ok"] is False
    assert res["category"] == "ROBOTS_DISALLOWED"
    assert res["requests"] == 0


def test_non_allowlisted_host_not_fetched():
    with patch.object(poc, "_robots_allowed", return_value=True):
        res = poc.fetch_page("https://linkedin.com/jobs")
    assert res["ok"] is False
    assert res["category"] == "UNSUPPORTED"
    assert res["requests"] == 0


def test_timeout_handling():
    with patch.object(poc, "_robots_allowed", return_value=True):
        with patch.object(poc.Fetcher, "get", side_effect=Exception("read timed out")):
            res = poc.fetch_page("https://builtin.com/jobs")
    assert res["ok"] is False
    assert res["category"] == "TIMEOUT"
    assert res["requests"] == 1


def test_http_status_mapping():
    cases = [
        (429, b"x" * 100, "RATE_LIMITED"),
        (403, b"<html>captcha challenge just a moment</html>" + b"x" * 100, "BLOCKED"),
        (403, b"<html><body>forbidden page content here, login wall without keywords....................</body></html>", "AUTH_REQUIRED"),
        (500, b"<html><body>server error page with enough text to pass length checks....................</body></html>", "HTTP_ERROR"),
    ]
    for status, body, cat in cases:
        with patch.object(poc, "_robots_allowed", return_value=True):
            with patch.object(poc.Fetcher, "get", return_value=MagicMock(status=status, body=body)):
                res = poc.fetch_page("https://dice.com/jobs")
        assert res["category"] == cat, status
        assert res["status"] == status


# 10-11. Attribution + absolute URLs
def test_source_attribution():
    for host, html, base in [
        ("builtin.com", BUILTIN_HTML, "https://builtin.com/jobs"),
        ("dice.com", DICE_HTML, "https://www.dice.com/jobs"),
        ("ycombinator.com", YC_HTML, "https://www.ycombinator.com/jobs"),
    ]:
        jobs, _ = poc.parse_page(host, html, base)
        assert jobs and all(j["source"] == host for j in jobs)


def test_anchor_fallback_absolute_urls():
    html = ('<html><body><a href="/job/senior-qa-engineer/999">Senior QA Engineer, Platform Team</a>'
            '<a href="https://builtin.com/job/other-role/1000">Other Role Here Now</a></body></html>')
    jobs = poc.extract_anchors(poc.Selector(html), "https://builtin.com/jobs", "builtin.com")
    assert len(jobs) == 2
    assert jobs[0]["url"] == "https://builtin.com/job/senior-qa-engineer/999"
    assert jobs[0]["source"] == "builtin.com"


# 12-14. Gate + canonical + dedup (existing systems, unchanged)
def test_gate_integration():
    jobs, _ = poc.parse_page("builtin.com", BUILTIN_HTML, "https://builtin.com/jobs")
    passing, nonjob = filter_listings(jobs)
    assert len(passing) == 2 and nonjob == []


def test_canonical_id_generation():
    jobs, _ = poc.parse_page("dice.com", DICE_HTML, "https://www.dice.com/jobs")
    cid = compute_canonical_id(jobs[0]["title"], jobs[0]["company"], jobs[0]["location"], jobs[0]["url"])
    assert cid == compute_canonical_id(jobs[0]["title"], jobs[0]["company"], jobs[0]["location"], jobs[0]["url"])
    assert cid != compute_canonical_id("Other", "Other", "Remote", "https://www.dice.com/job-detail/aaa")


def test_duplicate_handling():
    html = ('<html><body><a href="/job-detail/9f8e7d6c-5b4a-3c2d-1e0f-a9b8c7d6e5f4">Platform Engineer, Cloud</a>'
            '<a href="/job-detail/9f8e7d6c-5b4a-3c2d-1e0f-a9b8c7d6e5f4">Platform Engineer, Cloud</a></body></html>')
    jobs = poc.extract_anchors(poc.Selector(html), "https://www.dice.com/jobs", "dice.com")
    assert len(jobs) == 1  # URL-deduped at extraction
    ids = [compute_canonical_id(j["title"], j["company"], j["location"], j["url"]) for j in jobs + jobs]
    assert len(set(ids)) == 1  # identical observations share one canonical id


# --- Phase 20B: card fixtures mirror OBSERVED builtin.com structure (2026-09-11):
# div[data-id="job-card"]#job-card-<id> root, title anchor with
# data-id="job-card-title" + data-builtin-track-job-id, /company/ links,
# fa-location-dot/fa-house-building icon + span pairs, div[data-job-id]
# collapse sections. Synthetic content, observed shapes. ---

CARD_HTML = """<html><body><main>
<div id="job-card-11131155" data-id="job-card"><div id="main"><div>
<h2><a href="/job/audio-engineer/11131155" data-id="job-card-title" data-builtin-track-job-id="11131155">Audio Engineer</a></h2>
<div><a href="/company/sciplay" data-id="company-title"><span>SciPlay</span></a></div>
<div><div><i class="fa-regular fa-house-building"></i></div><div><span>In-Office</span></div></div>
<div><div><i class="fa-regular fa-location-dot"></i></div><div><span>Cedar Falls, IA, USA</span></div></div>
<div id="drop-data-11131155" data-job-id="11131155"><div><div>Convert and adapt slot-machine audio for mobile, web, and laptop releases every cycle.</div></div></div>
<div><span>Top Skills:</span><span>Adobe Audition</span><span>Cubase</span></div>
</div></div></div>
<div id="job-card-11131035" data-id="job-card"><div id="main"><div>
<h2><a href="/job/sr-executive-assistant/11131035" data-id="job-card-title" data-builtin-track-job-id="11131035">Sr Executive Assistant</a></h2>
<div><a href="/company/servicenow" data-id="company-title"><span>ServiceNow</span></a></div>
<div><div><i class="fa-regular fa-house-building"></i></div><div><span>Hybrid</span></div></div>
<div><div><i class="fa-regular fa-location-dot"></i></div><div><span>Santa Clara, CA, USA</span></div></div>
<div id="drop-data-11131035" data-job-id="11131035"><div><div>Provides high-level executive support by managing complex calendars daily.</div></div></div>
</div></div></div>
<nav><a href="/jobs">Browse all jobs</a><a href="/job/audio-engineer/11131155">Audio Engineer</a><span>Boston, MA, USA</span></nav>
<a rel="next" href="/jobs?page=2">Next</a>
</main></body></html>"""

HYBRID_REMOTE_HTML = """<html><body><main>
<div id="job-card-1" data-id="job-card">
<h2><a href="/job/design-lead/10000001" data-id="job-card-title" data-builtin-track-job-id="10000001">Design Lead</a></h2>
<div><a href="/company/design-co">Design Co</a></div>
<div><div><i class="fa-regular fa-house-building"></i></div><div><span>Hybrid</span></div></div>
</div>
<div id="job-card-2" data-id="job-card">
<h2><a href="/job/support-agent/10000002" data-id="job-card-title" data-builtin-track-job-id="10000002">Support Agent</a></h2>
<div><a href="/company/help-co">Help Co</a></div>
<div><div><i class="fa-regular fa-house-building"></i></div><div><span>Remote</span></div></div>
</div>
</main></body></html>"""

CARD_LD_HTML = """<html><head>
<script type="application/ld+json">
{"@type": "JobPosting", "title": "Senior Backend Engineer",
 "hiringOrganization": {"name": "LD Corp"},
 "jobLocation": {"address": {"addressLocality": "Boston", "addressRegion": "MA"}},
 "url": "https://builtin.com/job/senior-backend-engineer/10451551",
 "description": "<p>Lead backend systems with Python. Full-time senior role here.</p>"}
</script></head><body><main>
<article>
<h2><a href="/job/senior-backend-engineer/10451551">Senior Backend Engineer</a></h2>
<div><a href="/company/wrong-co">Wrong Co</a><span>Chicago, IL</span></div>
</article>
</main></body></html>"""

CARD_PARTIAL_HTML = """<html><body><main>
<article>
<h2><a href="/job/qa-engineer/10451560">Senior QA Engineer, Platform Team</a></h2>
<div><span>Austin, TX</span></div>
</article>
<article>
<h2><a href="/job/support-specialist/10451561">Support Specialist</a></h2>
<div><a href="/company/help-inc">Help Inc</a></div>
</article>
</main></body></html>"""

CARD_DESC_CITY_HTML = """<html><body><main>
<article>
<h2><a href="/job/data-engineer/10451562">Data Engineer</a></h2>
<div><a href="/company/data-co">Data Co</a><span>Chicago, IL</span>
<p>We are hiring a data engineer to build pipelines. Our Austin, TX office hosts quarterly
onsites and team gatherings for distributed staff across many regions and time zones.</p></div>
</article>
</main></body></html>"""

PAGE2_HTML = """<html><body><main>
<article>
<h2><a href="/job/ml-engineer/10451570">Machine Learning Engineer</a></h2>
<div><a href="/company/gamma-inc">Gamma Inc</a><span>Denver, CO</span></div>
</article>
<article>
<h2><a href="/job/audio-engineer/11131155">Audio Engineer</a></h2>
<div><a href="/company/sciplay">SciPlay</a><span>Cedar Falls, IA, USA</span></div>
</article>
</main></body></html>"""

QUALITY_HTML = """<html><body><main>
<article><h2><a href="/job/role-one/20000001">Backend Engineer One</a></h2>
<div><a href="/company/co-one">Co One</a><span>Chicago, IL</span></div></article>
<article><h2><a href="/job/role-two/20000002">Backend Engineer Two</a></h2>
<div><a href="/company/co-two">Co Two</a><span>Austin, TX</span></div></article>
<article><h2><a href="/job/role-three/20000003">Backend Engineer Three</a></h2>
<div><a href="/company/co-three">Co Three</a><span>New York, NY</span></div></article>
<article><h2><a href="/job/role-four/20000004">Backend Engineer Four</a></h2>
<div><a href="/company/co-four">Co Four</a><span>San Francisco, CA</span></div></article>
<article><h2><a href="/job/role-five/20000005">Backend Engineer Five</a></h2>
<div><a href="/company/co-five">Co Five</a><span>Remote</span></div></article>
</main></body></html>"""


def _ok_page(html):
    return {"ok": True, "status": 200, "html": html, "category": "SUCCESS",
            "error": None, "duration_ms": 5, "requests": 1}


# 1-3. Card company/location extraction
def test_builtin_card_company_location():
    jobs, info = poc.parse_page("builtin.com", CARD_HTML, "https://builtin.com/jobs")
    assert len(jobs) == 2
    _contract_ok(jobs, "builtin.com")
    by_url = {j["url"]: j for j in jobs}
    j1 = by_url["https://builtin.com/job/audio-engineer/11131155"]
    j2 = by_url["https://builtin.com/job/sr-executive-assistant/11131035"]
    assert j1["title"] == "Audio Engineer"
    assert j1["company"] == "SciPlay"
    assert j1["location"] == "Cedar Falls, IA, USA"  # exact observed node text
    assert j2["company"] == "ServiceNow"
    assert j2["location"] == "Santa Clara, CA, USA"
    # listing-page description from the data-job-id section, not skills/nav
    assert "slot-machine" in j1["jd_text"]
    assert "Adobe" not in j1["jd_text"] and "Browse" not in j1["jd_text"]
    assert "calendars" in j2["jd_text"]


def test_builtin_card_jsonld_association_wins():
    jobs = poc.extract_builtin_card(poc.Selector(CARD_LD_HTML),
                                    "https://builtin.com/jobs", "builtin.com")
    assert len(jobs) == 1
    assert jobs[0]["company"] == "LD Corp"  # exact-URL JSON-LD beats card link
    assert jobs[0]["location"] == "Boston, MA"
    assert "Python" in jobs[0]["jd_text"] and "<" not in jobs[0]["jd_text"]


def test_builtin_card_missing_fields_safe_defaults():
    jobs, _ = poc.parse_page("builtin.com", CARD_PARTIAL_HTML, "https://builtin.com/jobs")
    assert len(jobs) == 2
    by_url = {j["url"]: j for j in jobs}
    qa = by_url["https://builtin.com/job/qa-engineer/10451560"]
    assert qa["company"] == "Builtin.Com"  # default, not fabricated
    assert qa["location"] == "Austin, TX"
    sup = by_url["https://builtin.com/job/support-specialist/10451561"]
    assert sup["company"] == "Help Inc"
    assert sup["location"] == ""  # no structural evidence -> empty, never default Remote


def test_location_hybrid_and_remote_markers():
    jobs, _ = poc.parse_page("builtin.com", HYBRID_REMOTE_HTML, "https://builtin.com/jobs")
    assert len(jobs) == 2
    by_url = {j["url"]: j for j in jobs}
    assert by_url["https://builtin.com/job/design-lead/10000001"]["location"] == "Hybrid"
    assert by_url["https://builtin.com/job/support-agent/10000002"]["location"] == "Remote"


def test_location_usa_form_grammar():
    assert poc._looks_like_location("Cedar Falls, IA, USA")
    assert poc._looks_like_location("Santa Clara, CA, USA")
    assert poc._looks_like_location("Chicago, IL")
    assert not poc._looks_like_location("Chicago, Illinois")
    assert not poc._looks_like_location("United States")


# 9. Card-boundary isolation (no bleed either direction)
def test_card_boundary_isolation():
    jobs, _ = poc.parse_page("builtin.com", CARD_HTML, "https://builtin.com/jobs")
    by_url = {j["url"]: j for j in jobs}
    j1 = by_url["https://builtin.com/job/audio-engineer/11131155"]
    j2 = by_url["https://builtin.com/job/sr-executive-assistant/11131035"]
    assert (j1["company"], j1["location"]) == ("SciPlay", "Cedar Falls, IA, USA")
    assert (j2["company"], j2["location"]) == ("ServiceNow", "Santa Clara, CA, USA")
    assert "ServiceNow" not in j1["company"] and "SciPlay" not in j2["company"]
    # nav-located "Boston, MA, USA" must not attach to either card
    assert all(j["location"] != "Boston, MA, USA" for j in jobs)


# 10. Navigation links never become jobs
def test_navigation_link_rejection():
    jobs, _ = poc.parse_page("builtin.com", CARD_HTML, "https://builtin.com/jobs")
    urls = [j["url"] for j in jobs]
    assert len(urls) == len(set(urls)) == 2  # nav duplicate collapsed
    assert not any(u.rstrip("/").endswith("/jobs") for u in urls)
    assert all("/job/" in u for u in urls)


def test_long_description_city_not_location():
    jobs, _ = poc.parse_page("builtin.com", CARD_DESC_CITY_HTML, "https://builtin.com/jobs")
    assert len(jobs) == 1
    assert jobs[0]["location"] == "Chicago, IL"  # short node wins, prose ignored
    assert jobs[0]["company"] == "Data Co"


def test_location_grammar_negatives():
    assert poc._looks_like_location("Chicago, IL")
    assert poc._looks_like_location("Remote")
    assert poc._looks_like_location("REMOTE")
    assert not poc._looks_like_location("Chicago")
    assert not poc._looks_like_location("IL")
    assert not poc._looks_like_location("View all 200 jobs in Chicago, IL today")
    assert not poc._looks_like_location("")
    assert not poc._looks_like_location("x" * 41)


# 11-14. Bounded pagination proof
def test_find_next_page():
    assert poc.find_next_page(CARD_HTML, "https://builtin.com/jobs") == "https://builtin.com/jobs?page=2"
    assert poc.find_next_page(PAGE2_HTML, "https://builtin.com/jobs?page=2") is None
    assert poc.find_next_page(PLAIN_HTML, "https://builtin.com/jobs") is None


def test_paginated_two_pages_merge_dedupe():
    with patch.object(poc, "fetch_page", side_effect=[_ok_page(CARD_HTML), _ok_page(PAGE2_HTML)]) as mf:
        res = poc.run_poc_paginated("builtin.com")
    assert mf.call_count == 2
    assert res["pages_fetched"] == 2
    assert res["failure_category"] == "SUCCESS"
    assert len(res["jobs"]) == 3  # 2 + 1 new, 1 duplicate collapsed
    assert res["duplicates_across_pages"] == 1
    assert all(j["source"] == "builtin.com" for j in res["jobs"])
    urls = [j["url"] for j in res["jobs"]]
    assert "https://builtin.com/job/ml-engineer/10451570" in urls


def test_paginated_no_next_single_page():
    with patch.object(poc, "fetch_page", side_effect=[_ok_page(PAGE2_HTML)]) as mf:
        res = poc.run_poc_paginated("builtin.com")
    assert mf.call_count == 1
    assert res["pages_fetched"] == 1
    assert res["failure_category"] == "SUCCESS"


def test_paginated_max_two_pages_enforced():
    page_with_next = PAGE2_HTML.replace("</main>", '<a rel="next" href="/jobs?page=3">Next</a></main>')
    with patch.object(poc, "fetch_page",
                      side_effect=[_ok_page(CARD_HTML), _ok_page(page_with_next)]) as mf:
        res = poc.run_poc_paginated("builtin.com")
    assert mf.call_count == 2  # never a third request
    assert res["pages_fetched"] == 2
    assert res["requests"] == 2


def test_paginated_robots_refusal():
    with patch.object(poc, "_robots_allowed", return_value=False):
        res = poc.run_poc_paginated("builtin.com")
    assert res["fetched"] is False
    assert res["failure_category"] == "ROBOTS_DISALLOWED"
    assert res["pages_fetched"] == 0
    assert res["requests"] == 0


# Quality targets on fixtures (Step 9)
def test_quality_targets_on_card_fixture():
    jobs, _ = poc.parse_page("builtin.com", QUALITY_HTML, "https://builtin.com/jobs")
    assert len(jobs) == 5
    q = poc.measure_quality(jobs, "builtin.com")
    assert q["title"] >= 0.95
    assert q["url"] >= 0.95
    assert q["company"] >= 0.90
    assert q["location"] >= 0.80  # 4 grammar hits + Remote documented lower bound
    assert [j["company"] for j in jobs] == ["Co One", "Co Two", "Co Three", "Co Four", "Co Five"]


def test_quality_description_on_jsonld_fixture():
    jobs, _ = poc.parse_page("builtin.com", BUILTIN_HTML, "https://builtin.com/jobs")
    q = poc.measure_quality(jobs, "builtin.com")
    assert q["description"] >= 0.80


# Gate verdicts on card jobs (JOB for postings, nav excluded upstream)
def test_card_jobs_gate_verdicts():
    jobs, _ = poc.parse_page("builtin.com", CARD_HTML, "https://builtin.com/jobs")
    passing, nonjob = filter_listings(jobs)
    assert len(passing) == 2 and nonjob == []
    from core.services.job_listing_gate import classify_listing
    assert all(classify_listing(j)[0] == "JOB" for j in passing)


# 15. No production DB write path
def test_no_production_db_write(monkeypatch):
    import ui.app
    import db.db_client

    def _blocked(*a, **k):
        raise RuntimeError("test isolation: production get_db() is blocked")
    monkeypatch.setattr(db.db_client, "get_db", _blocked)
    monkeypatch.setattr(ui.app, "get_db", _blocked)
    with patch.object(poc, "_robots_allowed", return_value=True):
        with patch.object(poc.Fetcher, "get",
                          return_value=MagicMock(status=200, body=BUILTIN_HTML.encode())):
            res = poc.run_poc("builtin.com")
    assert res["failure_category"] == "SUCCESS"
    assert len(res["jobs"]) == 2
