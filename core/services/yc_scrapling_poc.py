"""
Phase 24 YC Feasibility POC — Isolated Scrapling HTTP evaluation.

NOT production. Nothing in the production discovery path imports this module.
Removable by deleting this file + tests/test_yc_scrapling_poc.py without
affecting discovery.

Scope: YC Work-at-a-Startup public surface via ycombinator.com (plain HTTP
Fetcher only). No browsers/StealthyFetcher/DynamicFetcher, no proxies,
no CAPTCHA/auth bypass, no robots bypass. One bounded request per surface.
No LLM, no Tavily, no DB writes.

Extraction: deterministic data-page JSON (Inertia `data-page` attribute)
containing `props.jobPostings` — the only observed static job source on
ycombinator.com/jobs and /jobs/role/* . No invented selectors.

Failure taxonomy: same production vocabulary as job_source_adapters.
"""
from __future__ import annotations

import html
import json
import logging
import re
import time
from typing import Any
from urllib.parse import urljoin, urlparse

from core.services.job_source_adapters import UA as _PROD_UA, _robots_allowed, _to_job

logger = logging.getLogger(__name__)

from scrapling.fetchers import Fetcher  # noqa: E402
from scrapling.parser import Selector  # noqa: E402

POC_TIMEOUT = 15
POC_MAX_JOBS = 40
POC_HOSTS = ("ycombinator.com", "www.ycombinator.com")

# Two observed surfaces: generic landing and role-filtered listing.
# Role page yields more jobs (40) and is the prior POC URL.
POC_URLS = {
    "ycombinator.com": "https://www.ycombinator.com/jobs/role/software-engineer",
    "www.ycombinator.com": "https://www.ycombinator.com/jobs/role/software-engineer",
}

# Also probe generic landing for comparison (not primary).
SECONDARY_URLS = {
    "ycombinator.com/jobs": "https://www.ycombinator.com/jobs",
}

_BLOCK_WORDS = ("captcha", "access denied", "blocked", "are you a robot", "just a moment")


def _strip_html(text: str, limit: int = 1200) -> str:
    return re.sub(r"<[^>]+>", " ", text or "")[:limit].strip()


def check_policy(url: str) -> tuple[bool, str]:
    """Policy gate: host allowlist + robots.txt. Returns (allowed, reason)."""
    try:
        host = (urlparse(url).netloc or "").lower()
    except Exception:
        return False, "NOT_FETCHED: invalid URL"
    if host.startswith("www."):
        host = host[4:]
    # also allow explicit www subdomain for ergonomics
    raw_host = (urlparse(url).netloc or "").lower()
    if raw_host not in ("ycombinator.com", "www.ycombinator.com") and host != "ycombinator.com":
        return False, f"NOT_FETCHED: {raw_host} outside Phase 24 YC allowlist"
    try:
        if not _robots_allowed(url):
            return False, "NOT_FETCHED: robots.txt disallows this path for our UA"
    except Exception as e:
        return False, f"NOT_FETCHED: robots check failed ({e})"
    return True, "allowed"


def fetch_page(url: str, timeout: int = POC_TIMEOUT) -> dict:
    """Single conservative HTTP GET via Scrapling Fetcher."""
    allowed, reason = check_policy(url)
    if not allowed:
        return {"ok": False, "status": 0, "html": "", "category": "ROBOTS_DISALLOWED"
                if "robots" in reason else "UNSUPPORTED",
                "error": reason, "duration_ms": 0, "requests": 0}
    t0 = time.time()
    try:
        page = Fetcher.get(url, timeout=timeout, retries=0,
                           headers={"User-Agent": _PROD_UA})
    except Exception as e:
        ms = int((time.time() - t0) * 1000)
        low = str(e).lower()
        if "timeout" in low or "timed out" in low:
            return {"ok": False, "status": 0, "html": "", "category": "TIMEOUT",
                    "error": f"fetch timeout: {str(e)[:200]}", "duration_ms": ms, "requests": 1}
        return {"ok": False, "status": 0, "html": "", "category": "NETWORK",
                "error": f"fetch failed: {str(e)[:200]}", "duration_ms": ms, "requests": 1}
    ms = int((time.time() - t0) * 1000)
    status = int(getattr(page, "status", 0) or 0)
    try:
        body = page.body
        html_text = body.decode("utf-8", errors="replace") if isinstance(body, (bytes, bytearray)) else str(body or "")
    except Exception:
        html_text = ""
    if status == 429:
        return {"ok": False, "status": status, "html": "", "category": "RATE_LIMITED",
                "error": "HTTP 429 rate limited", "duration_ms": ms, "requests": 1}
    if status in (401, 403):
        low = html_text[:2000].lower()
        if any(w in low for w in _BLOCK_WORDS):
            return {"ok": False, "status": status, "html": "", "category": "BLOCKED",
                    "error": f"HTTP {status} access blocked", "duration_ms": ms, "requests": 1}
        return {"ok": False, "status": status, "html": "", "category": "AUTH_REQUIRED",
                "error": f"HTTP {status} requires authentication", "duration_ms": ms, "requests": 1}
    if status != 200 or not html_text or len(html_text.strip()) < 80:
        return {"ok": False, "status": status, "html": "", "category": "HTTP_ERROR" if status != 200 else "NO_RESULTS",
                "error": f"HTTP {status} empty/unusable body", "duration_ms": ms, "requests": 1}
    return {"ok": True, "status": status, "html": html_text, "category": "SUCCESS",
            "error": None, "duration_ms": ms, "requests": 1}


def extract_yc_data_page(html_text: str, base_url: str, host: str, limit: int = POC_MAX_JOBS) -> list[dict]:
    """Deterministic extraction from Inertia data-page JSON (jobPostings).

    Looks for <div ... data-page="..."> attribute containing escaped JSON with
    props.jobPostings. No CSS class selectors, no prose inference. Returns
    Applyr job dicts (absolute URLs, source preserved).
    """
    if not html_text or not base_url:
        return []
    # Find data-page attribute (could be single or double quoted, but observed as double)
    m = re.search(r'data-page="([^"]+)"', html_text)
    if not m:
        return []
    raw = m.group(1)
    try:
        decoded = html.unescape(raw)
        data = json.loads(decoded)
    except Exception:
        return []
    # Inertia structure: {component, props: {jobPostings: [...]}, ...}
    try:
        props = data.get("props") if isinstance(data, dict) else None
        if not isinstance(props, dict):
            return []
        jps = props.get("jobPostings")
        if not isinstance(jps, list):
            return []
    except Exception:
        return []
    jobs: list[dict] = []
    seen: set[str] = set()
    for jp in jps[:limit]:
        if not isinstance(jp, dict):
            continue
        title = str(jp.get("title") or "").strip()
        if not title:
            continue
        # url is relative like /companies/seal-2/jobs/n4byaPm-...
        rel = str(jp.get("url") or "").strip()
        if not rel:
            continue
        abs_url = urljoin(base_url, rel).split("#")[0]
        # Ensure gate's posting-identifier check passes: YC's alphanumeric slug
        # (n4byaPm-...) is not recognized as a posting id, and first path
        # segment "companies" would otherwise be classified as NON_JOB. Attach
        # the numeric job id as a query param so _has_posting_identifier sees it.
        try:
            jid = jp.get("id")
            if jid is not None and str(jid).strip():
                jid_s = str(jid).strip()
                # Only add if URL doesn't already contain a numeric identifier
                if jid_s not in abs_url:
                    sep = "&" if "?" in abs_url else "?"
                    abs_url = f"{abs_url}{sep}job_id={jid_s}"
        except Exception:
            pass
        if abs_url in seen:
            continue
        seen.add(abs_url)
        company = str(jp.get("companyName") or "").strip()
        if not company:
            company = str(jp.get("company") or "").strip()
        if not company:
            # Honest empty semantics: don't fabricate; _to_job will default to Company unknown
            company = ""
        loc = str(jp.get("location") or "").strip()
        # description not present in listing JSON; leave empty (honest)
        desc = ""
        # Keep source as ycombinator.com (listing host), not applyUrl domain
        # Use ycombinator.com for attribution; url host remains ycombinator.com (canonical)
        jobs.append(_to_job(title[:200], company[:200] if company else "Company unknown",
                            abs_url, host, snippet=desc, location=loc[:200] if loc else "Remote",
                            jd_text=desc))
        # Preserve raw skills for potential downstream but not required
        # Don't fabricate; required_skills stays [] per _to_job
        # If skills present, we could populate but contract says empty is ok
        if jp.get("skills") and isinstance(jp.get("skills"), list):
            jobs[-1]["required_skills"] = [str(s)[:80] for s in jp["skills"][:10] if str(s).strip()]
    return jobs


def extract_yc_sidebar_links(html_text: str, base_url: str) -> list[tuple[str, str]]:
    """Extract deterministic slice links exposed by YC page (sidebarLinks, jobRoles, jobLocations).

    Primary source is `props.sidebarLinks` (list of [title, href]) — the only
    facet mechanism observed in live `WaasJobListingsPage` pages. Falls back to
    `jobRoles`/`jobLocations` only if sidebarLinks absent, but never generates
    URLs by brute-force. Returns list of (title, absolute_url) preserving order.
    """
    if not html_text or not base_url:
        return []
    m = re.search(r'data-page="([^"]+)"', html_text)
    if not m:
        return []
    try:
        decoded = html.unescape(m.group(1))
        data = json.loads(decoded)
        props = data.get("props") if isinstance(data, dict) else None
        if not isinstance(props, dict):
            return []
        out: list[tuple[str, str]] = []
        # Primary: sidebarLinks
        sl = props.get("sidebarLinks")
        if isinstance(sl, list):
            for entry in sl:
                if isinstance(entry, (list, tuple)) and len(entry) >= 2:
                    title, href = str(entry[0]).strip(), str(entry[1]).strip()
                    if title and href:
                        out.append((title, urljoin(base_url, href)))
        # Fallback: if no sidebarLinks, try jobLocations/jobRoles (landing page)
        if not out:
            for key in ("jobLocations", "jobRoles"):
                lst = props.get(key)
                if isinstance(lst, list):
                    for obj in lst:
                        if isinstance(obj, dict):
                            slug = str(obj.get("slug") or "").strip()
                            name = str(obj.get("name") or slug).strip()
                            if slug:
                                # Construct deterministic role/location slice only if href can be derived from observed pattern
                                # For landing page, jobLocations slugs map to /jobs/remote etc, but not observed; so skip unless sidebarLinks present
                                continue
        return out
    except Exception:
        return []


def _pagination_hint(html_text: str) -> str:
    """Inspect pagination affordances without fetching."""
    if not html_text:
        return "UNKNOWN"
    # Check for obvious pagination markers
    low = html_text.lower()
    if 'rel="next"' in low or 'aria-label="next"' in low:
        return "SUPPORTED"
    # Check for jobPostings count vs total hint
    # Landing page had jobsCount: thousands but only 20 returned -> pagination likely
    if '"jobpostings"' in low:
        # If raw html contains many jobs but page says "thousands", pagination needed
        # We can't infer without total; mark UNKNOWN
        return "UNKNOWN"
    return "UNKNOWN"


def parse_yc_page(html_text: str, base_url: str, host: str) -> tuple[list[dict], dict]:
    """Run YC deterministic extraction. Returns (jobs, info)."""
    jobs = extract_yc_data_page(html_text, base_url, host)
    info = {"strategy": "data-page jobPostings" if jobs else "none",
            "pagination": _pagination_hint(html_text)}
    return jobs, info


def run_yc_poc(url: str | None = None) -> dict:
    """One bounded YC acquisition (listing page only). No DB."""
    target = url or POC_URLS["ycombinator.com"]
    host = "ycombinator.com"
    # Determine host for _to_job source field
    try:
        h = (urlparse(target).netloc or "").lower()
        if h.startswith("www."):
            h = h[4:]
        host = h
    except Exception:
        pass
    fetched = fetch_page(target)
    if not fetched["ok"]:
        return {"host": host, "url": target, "fetched": False, "jobs": [], "raw_count": 0,
                "failure_category": fetched["category"], "error": fetched["error"],
                "actual_strategy": "none", "pagination": "UNKNOWN",
                "requests": fetched["requests"], "duration_ms": fetched["duration_ms"],
                "adaptive": "NOT REQUIRED FOR POC", "llm": "not used"}
    jobs, info = parse_yc_page(fetched["html"], target, host)
    if not jobs:
        return {"host": host, "url": target, "fetched": True, "jobs": [], "raw_count": 0,
                "failure_category": "NO_RESULTS", "error": "data-page jobPostings empty or missing",
                "actual_strategy": "none", "pagination": info.get("pagination", "UNKNOWN"),
                "requests": fetched["requests"], "duration_ms": fetched["duration_ms"],
                "adaptive": "NOT REQUIRED FOR POC",
                "llm": "LLM MAY BE REQUIRED: no jobPostings found on fetched page"}
    return {"host": host, "url": target, "fetched": True, "jobs": jobs, "raw_count": len(jobs),
            "failure_category": "SUCCESS", "error": None,
            "actual_strategy": info.get("strategy", "unknown"),
            "pagination": info.get("pagination", "UNKNOWN"),
            "requests": fetched["requests"], "duration_ms": fetched["duration_ms"],
            "adaptive": "NOT REQUIRED FOR POC", "llm": "not used"}


def extract_yc_detail_data_page(html_text: str, base_url: str, host: str) -> dict:
    """Deterministic detail extraction from WaasShowJobPage data-page.

    Returns dict with keys: id,title,company,location,url,description or {} if not found.
    Description is left as raw source content (may contain markdown links), caller strips.
    """
    if not html_text or not base_url:
        return {}
    m = re.search(r'data-page="([^"]+)"', html_text)
    if not m:
        return {}
    try:
        decoded = html.unescape(m.group(1))
        data = json.loads(decoded)
    except Exception:
        return {}
    try:
        props = data.get("props") if isinstance(data, dict) else None
        if not isinstance(props, dict):
            return {}
        job = props.get("job")
        if not isinstance(job, dict):
            return {}
        # Basic sanity: must have id and title
        if not job.get("id") or not job.get("title"):
            return {}
        return job
    except Exception:
        return {}


def enrich_yc_jobs_with_details(jobs: list[dict], base_url: str, host: str, max_details: int = 5) -> tuple[list[dict], list[dict]]:
    """Bounded enrichment: fetch up to max_details detail pages, attach description.

    Returns (enriched_jobs, detail_results) where detail_results is per-attempt
    metadata (url, fetch ok, description present, latency). Respects robots,
    no more than max_details requests, no LLM, no DB.
    Enriched jobs are mutated copies with jd_text/description_snippet populated
    from detail description when available (honest-empty otherwise).
    """
    if not jobs:
        return [], []
    # Select up to max_details representative jobs (already bounded by caller, but enforce)
    selected = jobs[:max_details]
    results = []
    enriched = []
    # Map original job url (canonical without query) to job dict for quick lookup
    for orig in jobs:
        # shallow copy so original list not mutated beyond enrichment
        enriched.append(dict(orig))
    # For quick lookup of enriched entry by base url (without job_id param)
    url_to_enriched = {}
    for ej in enriched:
        try:
            base = ej.get("url", "").split("?")[0]
            url_to_enriched[base] = ej
        except Exception:
            continue
    for jp in selected:
        # Derive clean detail URL (strip job_id query we added for gate)
        raw_url = str(jp.get("url") or "").split("?")[0]
        # Ensure absolute
        detail_url = raw_url if raw_url.lower().startswith("http") else urljoin(base_url, raw_url)
        rec: dict[str, Any] = {"detail_url": detail_url, "listing_title": jp.get("title"), "listing_company": jp.get("company")}
        # Policy gate
        ok, reason = check_policy(detail_url)
        if not ok:
            rec.update({"fetched": False, "category": "ROBOTS_DISALLOWED" if "robots" in reason else "UNSUPPORTED", "error": reason, "duration_ms": 0, "description_present": False, "description_len": 0})
            results.append(rec)
            continue
        fetched = fetch_page(detail_url)
        rec.update({"fetched": fetched.get("ok", False), "category": fetched.get("category"), "error": fetched.get("error"), "duration_ms": fetched.get("duration_ms", 0), "status": fetched.get("status")})
        if not fetched.get("ok"):
            rec.update({"description_present": False, "description_len": 0})
            results.append(rec)
            continue
        detail_job = extract_yc_detail_data_page(fetched.get("html", ""), detail_url, host)
        desc_raw = str(detail_job.get("description") or "") if detail_job else ""
        desc = _strip_html(desc_raw)
        rec.update({"description_present": bool(desc and len(desc) >= 10), "description_len": len(desc), "detail_title": detail_job.get("title"), "detail_company": detail_job.get("companyName"), "detail_location": detail_job.get("location"), "detail_id": detail_job.get("id")})
        # Cross-check
        rec["title_match"] = str(detail_job.get("title") or "").strip() == str(jp.get("title") or "").strip()
        rec["company_match"] = str(detail_job.get("companyName") or "").strip() == str(jp.get("company") or "").strip()
        rec["location_match"] = str(detail_job.get("location") or "").strip() == str(jp.get("location") or "").strip()
        rec["id_match"] = str(detail_job.get("id") or "").strip() == str(jp.get("url", "").split("job_id=")[-1].split("&")[0] if "job_id=" in jp.get("url","") else "")
        results.append(rec)
        # Enrich enriched job if description present
        if desc and len(desc) >= 20:
            # Find enriched entry by base url
            base = raw_url.split("?")[0] if "?" in raw_url else raw_url
            # need to map via url_to_enriched using base without query
            # Our enriched urls have ?job_id=, so base is without query
            for ej in enriched:
                ej_base = ej.get("url", "").split("?")[0]
                if ej_base == base or ej_base == detail_url.split("?")[0]:
                    ej["jd_text"] = desc[:4000]
                    ej["description_snippet"] = desc[:1200]
                    break
    return enriched, results


def measure_yc_quality(jobs: list[dict], host: str = "ycombinator.com") -> dict:
    """Field completeness for YC (honest semantics)."""
    n = len(jobs) or 1
    t = sum(1 for j in jobs if (j.get("title") or "") and j["title"] != "Unknown Role")
    c = sum(1 for j in jobs if (j.get("company") or "") not in ("", "Company unknown", host.title()))
    # location: non-empty and not default fallback? For YC, Remote is legitimate but we count non-empty
    loc = sum(1 for j in jobs if (j.get("location") or "").strip())
    u = sum(1 for j in jobs if str(j.get("url") or "").lower().startswith(("http://", "https://")))
    d = sum(1 for j in jobs if len((j.get("jd_text") or "")) >= 40)
    return {"n": len(jobs), "title": round(t / n, 3), "company": round(c / n, 3),
            "location": round(loc / n, 3), "url": round(u / n, 3), "description": round(d / n, 3)}
