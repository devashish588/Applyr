"""
Job Source Adapters — minimal per-source fetch+normalize with common contract.
Each adapter returns (jobs: list[dict], failure_category, error) without DB writes.
Respects robots via simple check (robots.txt disallow for path), rate limit, User-Agent.
No fabricated jobs. No stealth/CAPTCHA bypass.
"""
from __future__ import annotations

import html as html_lib
import json
import logging
import os
import re
import threading
import time
from typing import Tuple
from urllib.parse import urlparse, urljoin
from urllib.robotparser import RobotFileParser

import requests
from requests.exceptions import Timeout, RequestException

logger = logging.getLogger(__name__)

UA = "Applyr/2.0 (+https://applyr.local) Mozilla/5.0"
TIMEOUT = 12

FAIL = {
    "SUCCESS", "NO_RESULTS", "TIMEOUT", "HTTP_ERROR", "BLOCKED",
    "ROBOTS_DISALLOWED", "AUTH_REQUIRED", "AUTH", "PARSER_ERROR", "SCHEMA_CHANGED",
    "RATE_LIMITED", "UNSUPPORTED", "NETWORK", "PROVIDER_ERROR", "FILTERED", "UNKNOWN",
}

# Hosts that serve a documented, public, keyless JSON API but return 401 on
# arbitrary undefined paths (including /robots.txt itself) — e.g. Ashby's
# posting-api gateway. Python's RobotFileParser treats a 401/403 on robots.txt
# as "disallow everything", which would wrongly block the real, intentionally
# public data endpoint (verified by direct request: 200 JSON, no auth needed).
KNOWN_PUBLIC_API_HOSTS = {"api.ashbyhq.com"}

_ROBOTS_CACHE: dict[str, tuple[float, RobotFileParser | None]] = {}
_ROBOTS_TTL = 3600.0

def _robots_for(origin: str) -> RobotFileParser | None:
    """Parsed robots.txt for an origin, cached for an hour. None = no rules apply.

    Fetched with Applyr's own user agent: CDNs such as Cloudflare answer 403 to
    urllib's default agent, which RobotFileParser.read() would turn into
    "disallow everything". Per RFC 9309, a 4xx robots.txt means no rules.
    """
    import time
    hit = _ROBOTS_CACHE.get(origin)
    if hit and time.monotonic() - hit[0] < _ROBOTS_TTL:
        return hit[1]
    rp = None
    try:
        r = requests.get(f"{origin}/robots.txt", headers={"User-Agent": UA}, timeout=TIMEOUT)
        if 200 <= r.status_code < 300:
            rp = RobotFileParser()
            rp.parse(r.text.splitlines())
    except Exception:
        rp = None  # fail-open for availability
    _ROBOTS_CACHE[origin] = (time.monotonic(), rp)
    return rp

def _robots_allowed(url: str) -> bool:
    p = urlparse(url)
    if p.netloc.lower() in KNOWN_PUBLIC_API_HOSTS:
        return True
    rp = _robots_for(f"{p.scheme}://{p.netloc}")
    return True if rp is None else rp.can_fetch(UA, url)

def _http_get(url: str) -> Tuple[int, str, str | None]:
    """GET url, return (status, text, error_category)."""
    if not _robots_allowed(url):
        return 0, "", "ROBOTS_DISALLOWED"
    try:
        r = requests.get(url, headers={"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8"},
                         timeout=TIMEOUT, allow_redirects=True)
        if r.status_code == 429:
            return r.status_code, "", "RATE_LIMITED"
        if r.status_code == 401 or r.status_code == 403:
            # Check for explicit block vs auth
            body = r.text[:2000].lower()
            if "captcha" in body or "access denied" in body or "blocked" in body:
                return r.status_code, "", "BLOCKED"
            return r.status_code, "", "AUTH_REQUIRED"
        if r.status_code >= 400:
            return r.status_code, "", "HTTP_ERROR"
        return r.status_code, r.text, None
    except Timeout:
        return 0, "", "TIMEOUT"
    except RequestException as e:
        msg = str(e).lower()
        if "timeout" in msg:
            return 0, "", "TIMEOUT"
        if "connection" in msg or "name resolution" in msg or "dns" in msg:
            return 0, "", "NETWORK"
        return 0, "", "NETWORK"

def _http_json(method: str, url: str, body: dict | None = None, check_robots: bool = True) -> Tuple[int, dict | None, str | None]:
    """JSON request (GET or POST) with the same robots/UA/error categories as _http_get.
    Pass check_robots=False only when the caller already checked robots for this path."""
    if check_robots and not _robots_allowed(url):
        return 0, None, "ROBOTS_DISALLOWED"
    try:
        r = requests.request(method, url, json=body, timeout=TIMEOUT,
                             headers={"User-Agent": UA, "Accept": "application/json", "Content-Type": "application/json"})
    except Timeout:
        return 0, None, "TIMEOUT"
    except RequestException:
        return 0, None, "NETWORK"
    if r.status_code == 429:
        return r.status_code, None, "RATE_LIMITED"
    if r.status_code in (401, 403):
        return r.status_code, None, "AUTH_REQUIRED"
    if r.status_code >= 400:
        return r.status_code, None, "HTTP_ERROR"
    try:
        return r.status_code, r.json(), None
    except ValueError:
        return r.status_code, None, "PARSER_ERROR"

# Workday career sites: https://{tenant}.wd{N}.myworkdayjobs.com/[{locale}/]{site}[/job/...]
# back their UI with an undocumented but public JSON API at /wday/cxs/{tenant}/{site}/.
# The list endpoint rejects limit > 20 with HTTP 400, so it pages in 20s.
WORKDAY_PAGE = 20
WORKDAY_MAX_JOBS = 25
_LOCALE_RE = re.compile(r"^[a-z]{2}-[A-Z]{2}$")

def _workday_parts(url: str) -> tuple[str, str, str] | None:
    """Return (base, tenant, site) from any Workday careers or cxs URL."""
    p = urlparse(url)
    hm = re.match(r"^([^.]+)\.wd\d+\.myworkdayjobs\.com$", p.netloc.lower())
    if not hm:
        return None
    tenant = hm.group(1)
    parts = [s for s in p.path.split("/") if s]
    if len(parts) >= 3 and parts[0] == "wday" and parts[1] == "cxs":
        return f"{p.scheme}://{p.netloc}", parts[2], parts[3] if len(parts) > 3 else ""
    if parts and _LOCALE_RE.match(parts[0]):
        parts = parts[1:]
    if not parts:
        return None
    return f"{p.scheme}://{p.netloc}", tenant, parts[0]

def _workday_search_terms(profile: dict | None) -> list[str]:
    roles = ((profile or {}).get("job_preferences") or {}).get("target_roles") or []
    names = [r.get("role", "") if isinstance(r, dict) else str(r) for r in roles]
    return [n for n in names if n][:2]

def _workday_fetch(source, profile: dict | None) -> Tuple[list[dict], str, str | None, int]:
    parts = _workday_parts(source.url)
    if not parts or not parts[2]:
        return [], "UNSUPPORTED", "Could not extract Workday tenant/site from URL", 0
    base, tenant, site = parts
    cxs = f"{base}/wday/cxs/{tenant}/{site}"
    # One robots.txt check for the whole tenant API instead of one per request.
    if not _robots_allowed(f"{cxs}/jobs"):
        return [], "ROBOTS_DISALLOWED", "ROBOTS_DISALLOWED", 0
    postings: list[dict] = []
    seen: set[str] = set()
    # Search by the user's target roles first; fall back to the newest postings.
    for term in _workday_search_terms(profile) + [""]:
        offset = 0
        while len(postings) < WORKDAY_MAX_JOBS:
            status, data, cat = _http_json("POST", f"{cxs}/jobs", {
                "appliedFacets": {}, "limit": WORKDAY_PAGE, "offset": offset, "searchText": term}, check_robots=False)
            if cat:
                if postings:
                    break  # keep what we already have
                return [], cat, f"Workday API {status} {cat}" if status else cat, 0
            page = (data or {}).get("jobPostings") or []
            for jp in page:
                path = jp.get("externalPath")
                if path and path not in seen:
                    seen.add(path)
                    postings.append(jp)
            offset += WORKDAY_PAGE
            if len(page) < WORKDAY_PAGE or offset >= ((data or {}).get("total") or 0):
                break
        if postings:
            break
    postings = postings[:WORKDAY_MAX_JOBS]
    jobs = []
    for jp in postings:
        path = jp["externalPath"]
        title = jp.get("title") or "Unknown Role"
        loc = jp.get("locationsText") or "Remote"
        link = f"{base}/{site}{path}"
        desc, posted = "", ""
        _, detail, dcat = _http_json("GET", f"{cxs}{path}", check_robots=False)
        if not dcat and detail:
            info = detail.get("jobPostingInfo") or {}
            posted = str(info.get("startDate") or "")  # ISO date the posting went live
            link = info.get("externalUrl") or link
            loc = info.get("location") or loc
            desc = re.sub(r"<[^>]+>", " ", info.get("jobDescription") or "")
            desc = re.sub(r"\s+", " ", desc).strip()[:1200]
        jobs.append(_dated(_to_job(title, source.name, link, source.host, snippet=desc, location=str(loc), jd_text=desc), posted))
        time.sleep(0.15)  # be gentle: Workday tenants rate-limit bursts
    if not jobs:
        return [], "NO_RESULTS", "Workday returned 0 jobs", 0
    return jobs, "SUCCESS", None, len(postings)

def _to_job(title: str, company: str, url: str, source: str, snippet: str = "", location: str = "Remote", jd_text: str = "") -> dict:
    return {
        "title": (title or "Unknown Role").strip()[:200],
        "company": (company or "Company unknown").strip()[:200],
        "url": url,
        "source": source,
        "location": location,
        "type": "fulltime",
        "hr_email": None,
        "description_snippet": (snippet or jd_text or "")[:1200],
        "jd_text": jd_text or snippet or "",
        "required_skills": [],
    }


def _norm_result_url(url: str) -> str:
    """Compare URLs without scheme case, host case, a trailing slash or a #fragment."""
    p = urlparse((url or "").strip())
    if not p.netloc:
        return ""
    return f"{p.netloc.lower().removeprefix('www.')}{p.path.rstrip('/')}" + (f"?{p.query}" if p.query else "")


def _grounded_listings(listings: list, results: list, host: str) -> list[dict]:
    """Keep only model-extracted listings that point at a page the search actually returned.

    The model reads search snippets and may invent or rewrite a URL; a job whose link
    isn't one of the results is dropped. What we store comes from the search result
    itself: its URL and its snippet text (not the model's summary). Skills and location
    are kept only when that snippet text contains them.
    """
    by_url = {}
    for r in results:
        key = _norm_result_url(r.get("url") or "")
        if key:
            by_url.setdefault(key, r)
    out, seen = [], set()
    for j in listings:
        if not isinstance(j, dict):
            continue
        key = _norm_result_url(str(j.get("url") or ""))
        r = by_url.get(key)
        if r is None or key in seen:
            continue
        seen.add(key)
        real_text = " ".join(str(r.get(k) or "") for k in ("title", "content", "snippet")).strip()
        low = real_text.lower()
        loc = str(j.get("location") or "").strip()
        job = _to_job(j.get("title") or r.get("title") or "", j.get("company") or "", r["url"], host,
                      snippet=real_text[:1200], location=loc if loc and loc.lower() in low else "",
                      jd_text=real_text)
        job["required_skills"] = [s for s in (j.get("required_skills") or [])
                                  if isinstance(s, str) and s.strip() and s.strip().lower() in low]
        job["type"] = j.get("type") if j.get("type") in ("fulltime", "internship", "contract") else "fulltime"
        out.append(job)
    return out


def generic_html_adapter(source) -> Tuple[list[dict], str, str | None, int]:
    url = source.url
    status, html, cat = _http_get(url)
    if cat:
        return [], cat, f"HTTP {status} {cat}" if status else cat, 0
    if not html or len(html.strip()) < 80:
        return [], "NO_RESULTS", "Empty HTML", 0
    result = _extract_html_jobs(html, source, url)
    if result[0] or not _looks_js_rendered(html):
        return result
    # The page answered but its jobs are drawn by JavaScript: try once in a browser,
    # only where scheduled discovery turned that on (see _browser_render).
    rendered = _browser_render(url, getattr(source, "host", "") or "")
    if rendered:
        again = _extract_html_jobs(rendered, source, url)
        if again[0]:
            logger.info("[html_adapter] %s: %d jobs after browser rendering", getattr(source, "host", ""), len(again[0]))
            return again
    return result


def _extract_html_jobs(html: str, source, url: str) -> Tuple[list[dict], str, str | None, int]:
    """Job links (or a single job description) from one page's HTML."""
    # Minimal parse: use BeautifulSoup if available else regex
    try:
        from bs4 import BeautifulSoup
        soup = BeautifulSoup(html, "html.parser")
        text = soup.get_text(" ", strip=True)
        # collect anchors that look like jobs
        jobs = []
        for a in soup.find_all("a", href=True)[:200]:
            href = a["href"].strip()
            t = a.get_text(" ", strip=True)
            if not t or len(t) < 8 or len(t) > 120:
                continue
            # need job-ish title and link
            if not any(k in t.lower() for k in ("engineer", "developer", "manager", "analyst", "intern", "designer", "scientist", "lead", "specialist")):
                # still allow if href looks like greenhouse/lever/job
                if not any(k in href.lower() for k in ("/jobs", "/careers", "greenhouse", "lever", "workable", "ashby")):
                    continue
            abs_url = urljoin(url, href)
            # host must be same or ATS
            try:
                uh = urlparse(abs_url).netloc.lower()
                sh = urlparse(url).netloc.lower()
                if uh and sh and uh != sh and "greenhouse" not in uh and "lever" not in uh and "workable" not in uh:
                    continue
            except Exception:
                pass
            jobs.append(_to_job(t, source.name, abs_url, source.host, snippet=t, jd_text=t))
            if len(jobs) >= 20:
                break
        if jobs:
            return jobs, "SUCCESS", None, len(jobs)
        # fallback: treat page as single listing if it looks like a JD
        if len(text) > 800 and any(k in text.lower() for k in ("responsibilities", "requirements", "qualifications", "about us")):
            title = soup.title.string.strip() if soup.title and soup.title.string else source.name
            return [_to_job(title, source.name, url, source.host, snippet=text[:1200], jd_text=text[:4000])], "SUCCESS", None, 1
        return [], "NO_RESULTS", "No job links found", 0
    except ImportError:
        # regex fallback
        links = re.findall(r'<a[^>]+href=["\']([^"\']+)["\'][^>]*>([^<]{8,120})</a>', html, re.I)
        jobs = []
        for href, t in links[:80]:
            if len(t.strip()) < 8:
                continue
            abs_url = urljoin(url, href)
            jobs.append(_to_job(t.strip(), source.name, abs_url, source.host, snippet=t.strip()))
            if len(jobs) >= 15:
                break
        if jobs:
            return jobs, "SUCCESS", None, len(jobs)
        return [], "NO_RESULTS", "No job links (no bs4)", 0
    except Exception as e:
        return [], "PARSER_ERROR", str(e)[:500], 0


# -- Browser rendering for careers pages whose jobs are drawn by JavaScript --------
# Off unless APPLYR_BROWSER_FETCH=1, which only the scheduled-discovery GitHub
# Actions run sets (the Cloud Run image has no browser and no room for one).
# It renders a page that already answered a plain request: robots.txt is checked,
# the request carries Applyr's own user agent, Cloudflare solving stays off, and a
# challenge page counts as nothing found. Job boards that refuse scraping are
# never rendered; they are reached through search instead.
_SPA_MARKERS = ('id="root"', "id='root'", 'id="__next"', 'id="app"', "id='app'", "ng-version", "data-reactroot",
                "__NUXT__", "window.__INITIAL_STATE__")
_NO_BROWSER_HOSTS = ("linkedin.", "indeed.", "glassdoor.", "naukri.", "dice.com", "wellfound.", "arc.dev")
_CHALLENGE_MARKERS = ("cf-challenge", "challenge-platform", "captcha", "are you a robot", "access denied",
                      "verify you are human")
_browser_lock = threading.Lock()
_browser_used = 0


def _looks_js_rendered(html: str) -> bool:
    """A page with almost no text, or an empty app shell, is likely drawn by JavaScript."""
    low = (html or "").lower()
    if any(m.lower() in low for m in _SPA_MARKERS):
        return True
    text = re.sub(r"(?is)<(script|style|noscript)[^>]*>.*?</\1>", " ", html or "")
    text = re.sub(r"(?s)<[^>]+>", " ", text)
    return len(" ".join(text.split())) < 1500


def _browser_render(url: str, host: str) -> str | None:
    """Rendered HTML of one page, or None when off, over budget, refused or failed."""
    global _browser_used
    if os.getenv("APPLYR_BROWSER_FETCH", "").strip().lower() not in ("1", "true", "yes"):
        return None
    h = (host or urlparse(url).netloc).lower()
    if any(b in h for b in _NO_BROWSER_HOSTS) or not _robots_allowed(url):
        return None
    limit = int(os.getenv("APPLYR_BROWSER_FETCH_MAX", "10") or 10)
    with _browser_lock:
        if _browser_used >= limit:
            return None
        _browser_used += 1
    try:
        from scrapling.fetchers import StealthyFetcher
        page = StealthyFetcher.fetch(url, headless=True, useragent=UA, network_idle=True, disable_resources=True,
                                     block_ads=True, solve_cloudflare=False, timeout=30000)
    except Exception as e:  # browser not installed (Cloud Run), timeout, crash
        logger.info("[html_adapter] browser rendering unavailable for %s: %s", h, type(e).__name__)
        return None
    if getattr(page, "status", 0) != 200:
        return None
    rendered = str(getattr(page, "html_content", "") or "")
    if any(m in rendered.lower() for m in _CHALLENGE_MARKERS):
        return None
    return rendered or None


def rss_adapter(source) -> Tuple[list[dict], str, str | None, int]:
    url = source.url
    status, text, cat = _http_get(url)
    if cat:
        return [], cat, f"HTTP {status} {cat}" if status else cat, 0
    try:
        import feedparser
        feed = feedparser.parse(text)
        if feed.bozo and not feed.entries:
            return [], "PARSER_ERROR", str(feed.bozo_exception)[:500], 0
        jobs = []
        for e in feed.entries[:25]:
            title = getattr(e, "title", "") or ""
            link = getattr(e, "link", url) or url
            desc = getattr(e, "description", getattr(e, "summary", "")) or ""
            # strip html
            desc = re.sub(r"<[^>]+>", " ", desc)[:1200]
            jobs.append(_to_job(title, source.name, link, source.host, snippet=desc, jd_text=desc))
        if not jobs:
            return [], "NO_RESULTS", "Empty feed", 0
        # provider_raw is raw entry count before normalization
        return jobs, "SUCCESS", None, len(feed.entries[:25])
    except ImportError:
        # minimal xml regex fallback
        items = re.findall(r"<item[^>]*>(.*?)</item>", text, re.S | re.I)
        jobs = []
        for it in items[:25]:
            t = re.search(r"<title[^>]*>(.*?)</title>", it, re.S | re.I)
            l = re.search(r"<link[^>]*>(.*?)</link>", it, re.S | re.I)
            d = re.search(r"<description[^>]*>(.*?)</description>", it, re.S | re.I)
            title = re.sub(r"<[^>]+>", "", t.group(1)).strip() if t else "Unknown Role"
            link = re.sub(r"<[^>]+>", "", l.group(1)).strip() if l else url
            desc = re.sub(r"<[^>]+>", "", d.group(1)).strip()[:1200] if d else ""
            jobs.append(_to_job(title, source.name, link, source.host, snippet=desc, jd_text=desc))
        if not jobs:
            return [], "PARSER_ERROR", "feedparser not installed and regex found 0 items", 0
        return jobs, "SUCCESS", None, len(items[:25])
    except Exception as e:
        return [], "PARSER_ERROR", str(e)[:500], 0

def _is_remoteok_notice(j: dict) -> bool:
    """True when a RemoteOK feed element is the legal/attribution notice, not a job.

    Evidence: RemoteOK's documented live shape is a JSON array whose element [0]
    is `{"legal": ..., "last_updated": ...}` (confirmed via the publisher's API
    note plus independent client implementations mirroring the keys exactly).
    Detection mirrors that contract: "legal" present AND no job "id".
    Scoped to remoteok.com at the call site; generic behavior for all other
    hosts is unchanged.
    """
    return isinstance(j, dict) and "legal" in j and "id" not in j

def json_adapter(source) -> Tuple[list[dict], str, str | None, int]:
    url = source.url
    status, text, cat = _http_get(url)
    if cat:
        return [], cat, f"HTTP {status} {cat}" if status else cat, 0
    try:
        data = json.loads(text)
        # common shapes: list, {jobs: [...]}, {results: [...]}, Greenhouse {jobs: [...]}
        candidates = None
        if isinstance(data, list):
            candidates = data
        elif isinstance(data, dict):
            for k in ("jobs", "results", "data", "items", "listings", "positions"):
                if k in data and isinstance(data[k], list):
                    candidates = data[k]
                    break
            if candidates is None:
                # single job object
                if "title" in data and "company" in data or "title" in data:
                    candidates = [data]
        if not candidates:
            return [], "NO_RESULTS", "No job array in JSON", 0
        jobs = []
        # Phase 18C: skip RemoteOK's legal-notice element so it never becomes an
        # "Unknown Role" default job. Scoped to remoteok.com only.
        skip_notices = (getattr(source, "host", "") or "").lower() == "remoteok.com"
        for j in candidates[:25]:
            if not isinstance(j, dict):
                continue
            if skip_notices and _is_remoteok_notice(j):
                continue
            title = j.get("title") or j.get("name") or j.get("position") or "Unknown Role"
            company = j.get("company") or j.get("company_name") or j.get("organization") or source.name
            link = j.get("url") or j.get("absolute_url") or j.get("link") or j.get("apply_url") or url
            # Phase 18: resolve root-relative links (some public JSON feeds emit paths)
            # against the feed endpoint so downstream canonical identity sees absolute URLs.
            try:
                if isinstance(link, str) and link.startswith("/") and not link.startswith("//"):
                    link = urljoin(url, link)
            except Exception:
                pass
            loc = j.get("location") or j.get("city") or j.get("candidate_required_location") or "Remote"
            desc = j.get("description") or j.get("content") or j.get("snippet") or j.get("jd_text") or ""
            if isinstance(desc, str):
                desc = re.sub(r"<[^>]+>", " ", desc)[:1200]
            else:
                desc = ""
            jobs.append(_to_job(str(title), str(company), str(link), source.host, snippet=str(desc)[:1200], location=str(loc), jd_text=str(desc)))
        if not jobs:
            return [], "NO_RESULTS", "JSON array contained 0 mappable jobs", 0
        return jobs, "SUCCESS", None, len(candidates[:25])
    except json.JSONDecodeError as e:
        return [], "PARSER_ERROR", f"JSON decode: {e}", 0
    except Exception as e:
        return [], "PARSER_ERROR", str(e)[:500], 0

def _pick(postings, profile, resume_data, board: str):
    """Keep a board's best postings for this user; see core/services/relevance.py."""
    from core.services.relevance import rank
    picked, matched = rank(postings, profile, resume_data)
    if not picked:
        why = "matching your target roles" if postings else "listed"
        return None, ([], "NO_RESULTS", f"{board}: none of {len(postings)} openings {why}", len(postings))
    return picked, None

def _dated(job: dict, posted: str) -> dict:
    if posted:
        job["posted_at"] = posted[:19]
    return job

def ats_adapter(source, profile: dict | None = None, resume_data: dict | None = None) -> Tuple[list[dict], str, str | None, int]:
    url = source.url
    # Greenhouse: https://boards.greenhouse.io/embed/job_board?for=company  or https://boards-api.greenhouse.io/v1/board/company/jobs
    # Lever: https://api.lever.co/v0/postings/company?mode=json
    low = url.lower()
    try:
        if "myworkdayjobs.com" in low:
            return _workday_fetch(source, profile)
        if "greenhouse.io" in low:
            # extract company slug
            m = re.search(r"greenhouse\.io/(?:embed/job_board\?for=|v1/boards?/)([^/?&#]+)", low)
            company = m.group(1) if m else None
            if not company:
                netloc = urlparse(url).netloc.lower()
                if netloc in ("boards.greenhouse.io", "job-boards.greenhouse.io"):
                    # https://(job-)boards.greenhouse.io/{company} — company is the path, not the host
                    path_parts = [p for p in urlparse(url).path.split("/") if p]
                    company = path_parts[0] if path_parts else None
                else:
                    # company.greenhouse.io -> company (rarer vanity-subdomain shape)
                    hm = re.match(r"([^.]+)\.greenhouse\.io", netloc)
                    if hm:
                        company = hm.group(1)
            if not company:
                return [], "UNSUPPORTED", "Could not extract Greenhouse company slug from URL", 0
            # Greenhouse migrated this endpoint from /v1/board/ (singular) to
            # /v1/boards/ (plural) — the old path now 404s for every company.
            # content=true includes each description (HTML-escaped); without it
            # the fit scorer only ever saw the title.
            api = f"https://boards-api.greenhouse.io/v1/boards/{company}/jobs?content=true"
            status, text, cat = _http_get(api)
            if cat:
                return [], cat, f"Greenhouse API {status} {cat}" if status else cat, 0
            data = json.loads(text)
            jobs_raw = data.get("jobs", []) if isinstance(data, dict) else []
            from core.services.relevance import Posting
            postings = [Posting(title=j.get("title") or "",
                                location=str((j.get("location") or {}).get("name") if isinstance(j.get("location"), dict) else j.get("location") or ""),
                                posted=str(j.get("first_published") or j.get("updated_at") or ""), raw=j)
                        for j in jobs_raw if j.get("title")]
            picked, empty = _pick(postings, profile, resume_data, "Greenhouse")
            if empty:
                return empty
            jobs = []
            for p in picked:
                j = p.raw
                link = j.get("absolute_url") or url
                desc = html_lib.unescape(j.get("content") or "")
                desc = re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", desc)).strip()[:4000]
                jobs.append(_dated(_to_job(p.title, source.name, link, source.host, snippet=desc,
                                           location=p.location or "Remote", jd_text=desc), p.posted))
            return jobs, "SUCCESS", None, len(jobs_raw)
        if "lever.co" in low:
            m = re.search(r"lever\.co/([^/?&#]+)", low)
            company = m.group(1) if m else None
            if not company:
                # jobs.lever.co/company -> path is /company
                path_parts = [p for p in urlparse(url).path.split("/") if p]
                if path_parts:
                    company = path_parts[0]
            if not company:
                return [], "UNSUPPORTED", "Could not extract Lever company slug", 0
            api = f"https://api.lever.co/v0/postings/{company}?mode=json"
            status, text, cat = _http_get(api)
            if cat:
                return [], cat, f"Lever API {status} {cat}" if status else cat, 0
            data = json.loads(text)
            # Lever returns list
            lst = data if isinstance(data, list) else data.get("data") if isinstance(data, dict) else []
            from core.services.relevance import Posting
            from datetime import datetime as _dt, timezone as _tz
            def _lever_date(ms):
                try:
                    return _dt.fromtimestamp(int(ms) / 1000, _tz.utc).replace(tzinfo=None).isoformat(timespec="seconds")
                except (TypeError, ValueError, OSError):
                    return ""
            postings = [Posting(title=j.get("text") or j.get("title") or "",
                                location=str((j.get("categories") or {}).get("location") or j.get("location") or ""),
                                posted=_lever_date(j.get("createdAt")), raw=j)
                        for j in (lst or []) if (j.get("text") or j.get("title"))]
            picked, empty = _pick(postings, profile, resume_data, "Lever")
            if empty:
                return empty
            jobs = []
            for p in picked:
                j = p.raw
                link = j.get("hostedUrl") or j.get("applyUrl") or j.get("url") or url
                desc = j.get("descriptionPlain") or re.sub(r"<[^>]+>", " ", j.get("description") or "")
                lists = " ".join(f"{l.get('text', '')}: {re.sub(r'<[^>]+>', ' ', l.get('content', ''))}" for l in j.get("lists") or [])
                desc = re.sub(r"\s+", " ", f"{desc} {lists}").strip()[:4000]
                jobs.append(_dated(_to_job(p.title, source.name, link, source.host, snippet=desc,
                                           location=p.location or "Remote", jd_text=desc), p.posted))
            return jobs, "SUCCESS", None, len(lst or [])
        if "ashbyhq.com" in low:
            # jobs.ashbyhq.com/company or jobs.ashbyhq.com/company/<job-id> -> path's first segment is the board name
            path_parts = [p for p in urlparse(url).path.split("/") if p]
            company = path_parts[0] if path_parts else None
            if not company:
                return [], "UNSUPPORTED", "Could not extract Ashby board name from URL", 0
            api = f"https://api.ashbyhq.com/posting-api/job-board/{company}?includeCompensation=false"
            status, text, cat = _http_get(api)
            if cat:
                return [], cat, f"Ashby API {status} {cat}" if status else cat, 0
            data = json.loads(text)
            jobs_raw = data.get("jobs", []) if isinstance(data, dict) else []
            from core.services.relevance import Posting
            def _ashby_loc(j):
                main = j.get("location") or (j.get("address") or {}).get("postalAddress", {}).get("addressLocality") or ""
                extra = [s.get("location") for s in j.get("secondaryLocations") or [] if isinstance(s, dict) and s.get("location")]
                loc = ", ".join([str(main)] + extra[:3]) if main else ", ".join(extra[:3])
                return f"Remote, {loc}" if j.get("isRemote") and "remote" not in loc.lower() else loc
            postings = [Posting(title=j.get("title") or "", location=_ashby_loc(j),
                                posted=str(j.get("publishedAt") or ""), raw=j)
                        for j in jobs_raw if j.get("title") and j.get("isListed", True)]
            picked, empty = _pick(postings, profile, resume_data, "Ashby")
            if empty:
                return empty
            jobs = []
            for p in picked:
                j = p.raw
                link = j.get("jobUrl") or j.get("applyUrl") or url
                desc = j.get("descriptionPlain") or re.sub(r"<[^>]+>", " ", j.get("descriptionHtml") or "")
                desc = re.sub(r"\s+", " ", desc).strip()[:4000]
                jobs.append(_dated(_to_job(p.title, source.name, link, source.host, snippet=desc,
                                           location=p.location or "Remote", jd_text=desc), p.posted))
            return jobs, "SUCCESS", None, len(jobs_raw)
        if "workable.com" in low or "recruitee.com" in low:
            return _workable_recruitee_fetch(source, profile, resume_data)
        # generic ATS fallback: treat as JSON
        return json_adapter(source)
    except Exception as e:
        return [], "PARSER_ERROR", str(e)[:500], 0

def _html_text(html: str, limit: int = 4000) -> str:
    return re.sub(r"\s+", " ", re.sub(r"<[^>]+>", " ", html or "")).strip()[:limit]


def workable_recruitee_board(url: str) -> tuple[str, str] | None:
    """("workable" | "recruitee", board name) from a board or job URL."""
    p = urlparse(url)
    host = p.netloc.lower()
    parts = [x for x in p.path.split("/") if x]
    if host == "apply.workable.com" and parts and parts[0] not in ("api", "j"):
        return "workable", parts[0]
    m = re.match(r"^([a-z0-9-]+)\.recruitee\.com$", host)
    if m and m.group(1) not in ("www", "api", "app"):
        return "recruitee", m.group(1)
    return None


def _workable_recruitee_fetch(source, profile, resume_data) -> Tuple[list[dict], str, str | None, int]:
    """Workable (apply.workable.com/{account}) and Recruitee ({company}.recruitee.com) public job APIs.

    Job links are written as apply.workable.com/{account}/j/{code}/ and
    {company}.recruitee.com/o/{slug}, so the daily live check can find the board again."""
    board = workable_recruitee_board(source.url)
    if not board:
        return [], "UNSUPPORTED", "Could not read the board name from the URL", 0
    kind, name = board
    from core.services.relevance import Posting
    if kind == "workable":
        status, text, cat = _http_get(f"https://apply.workable.com/api/v1/widget/accounts/{name}?details=true")
        if cat:
            return [], cat, f"Workable API {status} {cat}" if status else cat, 0
        rows = (json.loads(text) or {}).get("jobs", [])
        def loc(j):
            place = ", ".join(x for x in (j.get("city"), j.get("state"), j.get("country")) if x)
            return f"Remote, {place}" if j.get("telecommuting") else place
        postings = [Posting(title=j.get("title") or "", location=loc(j),
                            posted=str(j.get("published_on") or j.get("created_at") or ""), raw=j)
                    for j in rows if j.get("title") and j.get("shortcode")]
        link = lambda j: f"https://apply.workable.com/{name}/j/{j['shortcode']}/"
        desc = lambda j: _html_text(j.get("description") or "")
    else:
        status, text, cat = _http_get(f"https://{name}.recruitee.com/api/offers/")
        if cat:
            return [], cat, f"Recruitee API {status} {cat}" if status else cat, 0
        rows = [o for o in (json.loads(text) or {}).get("offers", []) if o.get("status", "published") == "published"]
        loc = lambda o: (f"Remote, {o.get('location') or ''}" if o.get("remote") else str(o.get("location") or "")).strip(", ")
        postings = [Posting(title=o.get("title") or "", location=loc(o),
                            posted=str(o.get("published_at") or o.get("created_at") or "")[:19], raw=o)
                    for o in rows if o.get("title") and o.get("slug")]
        link = lambda o: f"https://{name}.recruitee.com/o/{o['slug']}"
        desc = lambda o: _html_text((o.get("description") or "") + " " + (o.get("requirements") or ""))
    picked, empty = _pick(postings, profile, resume_data, kind.title())
    if empty:
        return empty
    jobs = []
    for p in picked:
        d = desc(p.raw)
        jobs.append(_dated(_to_job(p.title, source.name, link(p.raw), source.host, snippet=d,
                                   location=p.location or "Remote", jd_text=d), p.posted))
    return jobs, "SUCCESS", None, len(rows)


def github_list_adapter(source, profile: dict | None = None,
                        resume_data: dict | None = None) -> Tuple[list[dict], str, str | None, int]:
    """Community GitHub job lists (SimplifyJobs etc.) — see core/services/github_job_lists.py."""
    from core.services.github_job_lists import fetch_jobs
    return fetch_jobs(source, profile, _http_get, resume_data)

def fresherflow_adapter(source, profile: dict | None = None,
                        resume_data: dict | None = None) -> Tuple[list[dict], str, str | None, int]:
    """FresherFlow's public catalog of Indian fresher jobs — see core/services/fresherflow_feed.py."""
    from core.services.fresherflow_feed import fetch_jobs
    return fetch_jobs(source, profile, _http_get, resume_data)

def hirastra_adapter(source, profile: dict | None = None,
                     resume_data: dict | None = None) -> Tuple[list[dict], str, str | None, int]:
    from core.services.hirastra_feed import fetch_jobs
    return fetch_jobs(source, profile, _http_get, resume_data)


def jobspy_adapter(source, profile: dict | None = None,
                   resume_data: dict | None = None) -> Tuple[list[dict], str, str | None, int]:
    """LinkedIn/Indeed/Naukri/... through JobSpy — see core/services/jobspy_source.py."""
    from core.services.jobspy_source import fetch_jobs
    return fetch_jobs(source, profile, resume_data)

def scrapling_http_adapter(source, profile: dict | None = None, resume_data: dict | None = None) -> Tuple[list[dict], str, str | None, int]:
    """Production Scrapling HTTP acquisition (builtin.com + ycombinator.com).

    Reuses hardened fetch+extract implementations from scrapling_poc / yc_scrapling_poc
    (single implementation per host — no duplicate extractor). Plain HTTP Fetcher only:
    no browsers/stealth/proxies; robots/UA/timeout shared. For ycombinator.com the
    bounded slice mechanism (Phase 27) aggregates baseline + up to 8 sidebar links
    exposed by the baseline page. Returns standard 4-tuple; provider_raw is
    extracted candidate count on SUCCESS.
    """
    _ = profile
    _ = resume_data
    host = (getattr(source, "host", "") or "").lower()
    url = getattr(source, "url", "") or ""
    if host not in ("builtin.com", "ycombinator.com", "www.ycombinator.com"):
        return [], "UNSUPPORTED", "ScraplingHTTPAdapter supports builtin.com and ycombinator.com only", 0
    if host == "www.ycombinator.com":
        host = "ycombinator.com"
    if not url:
        return [], "UNSUPPORTED", "missing source URL", 0
    # --- ycombinator.com bounded slicing (Phase 27) ---
    if host == "ycombinator.com":
        try:
            from core.services import yc_scrapling_poc as _ypoc
        except Exception as e:
            return [], "UNSUPPORTED", f"yc scrapling POC unavailable: {e}"[:500], 0
        try:
            fetched = _ypoc.fetch_page(url)
        except Exception as e:
            return [], "UNKNOWN", f"yc fetch failed: {e}"[:500], 0
        if not fetched.get("ok"):
            return [], fetched.get("category") or "UNKNOWN", (fetched.get("error") or "")[:500], 0
        try:
            jobs, _info = _ypoc.parse_yc_page(fetched.get("html") or "", url, host)
        except Exception as e:
            return [], "PARSER_ERROR", f"yc parse failed: {e}"[:500], 0
        if not jobs:
            return [], "NO_RESULTS", "strategies found 0 candidates", 0
        # Bounded slice enumeration (max 8 additional, total max 9)
        try:
            slice_links = _ypoc.extract_yc_sidebar_links(fetched.get("html") or "", url)
        except Exception:
            slice_links = []
        if slice_links and len(slice_links) > 8:
            logger.warning("[scrapling] ycombinator sidebarLinks %d exceeds bound 8, truncating to 8", len(slice_links))
            slice_links = slice_links[:8]
        # Aggregate with URL dedup
        seen = {j.get("url") for j in jobs if j.get("url")}
        aggregated = list(jobs)
        for _title, href in slice_links[:8]:
            try:
                # Policy gate already inside fetch_page, but double-check
                ok, _ = _ypoc.check_policy(href)
                if not ok:
                    continue
                f2 = _ypoc.fetch_page(href)
                if not f2.get("ok"):
                    continue
                more, _ = _ypoc.parse_yc_page(f2.get("html") or "", href, host)
                for mj in more:
                    u = mj.get("url")
                    if u and u not in seen:
                        seen.add(u)
                        aggregated.append(mj)
            except Exception:
                continue
        if not aggregated:
            return [], "NO_RESULTS", "strategies found 0 candidates", 0
        return aggregated, "SUCCESS", None, len(aggregated)
    # --- builtin.com (Phase 21) ---
    try:
        from core.services import scrapling_poc as _poc
    except Exception as e:
        return [], "UNSUPPORTED", f"scrapling POC module unavailable: {e}"[:500], 0
    try:
        fetched = _poc.fetch_page(url)
    except Exception as e:
        return [], "UNKNOWN", f"scrapling fetch failed: {e}"[:500], 0
    if not fetched.get("ok"):
        return [], fetched.get("category") or "UNKNOWN", (fetched.get("error") or "")[:500], 0
    try:
        jobs, _info = _poc.parse_page("builtin.com", fetched.get("html") or "", url)
    except Exception as e:
        return [], "PARSER_ERROR", f"scrapling parse failed: {e}"[:500], 0
    if not jobs:
        return [], "NO_RESULTS", "strategies found 0 candidates", 0
    return jobs, "SUCCESS", None, len(jobs)

def _looks_like_empty_json(text: str) -> bool:
    """True when text is structurally valid JSON denoting zero jobs ([] or {"jobs": []}).

    Used only to distinguish a legitimate empty extraction (NO_RESULTS) from
    unparseable model output (PARSER_ERROR). Mirrors the fence handling of the
    canonical parser without duplicating it.
    """
    t = (text or "").strip()
    if "```" in t:
        m = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", t)
        if m:
            t = m.group(1).strip()
    try:
        data = json.loads(t)
    except Exception:
        return False
    if isinstance(data, list):
        return len(data) == 0
    if isinstance(data, dict):
        lists = [v for v in data.values() if isinstance(v, list)]
        if lists:
            return all(len(v) == 0 for v in lists)
        return True
    return False


# SearchAdapter wraps existing web_research_agent per-source site-filtered Tavily call
def search_adapter(source, profile: dict, resume_data: dict | None) -> Tuple[list[dict], str, str | None, int]:
    # For built-in search sources, we run a site-specific Tavily query (one host only)
    # Reuse _run_tavily + LLM extraction via agents pipeline but scoped to single host
    host = source.host
    # Build minimal query from resume/profile
    prefs = (profile or {}).get("job_preferences", {})
    roles = []
    skills: list[str] = []
    if resume_data:
        roles = resume_data.get("roles_json") or resume_data.get("roles") or []
        skills = resume_data.get("skills_json") or resume_data.get("skills") or []
        if not roles:
            parsed = resume_data.get("parsed_json") or {}
            roles = parsed.get("roles", [])
        if not skills:
            parsed = resume_data.get("parsed_json") or {}
            skills = parsed.get("skills", [])
    if not roles:
        roles = prefs.get("target_roles", ["Software Engineer"])
    if not skills:
        sd = (profile or {}).get("skills", {})
        skills = (sd.get("languages", []) + sd.get("frameworks", []) + sd.get("tools", []))[:10]
    def _role_name(r): return r.get("role", "") if isinstance(r, dict) else r
    role_str = " OR ".join(f'"{_role_name(r)}"' for r in roles[:3] if _role_name(r))
    skill_str = " ".join(skills[:6])
    loc = (prefs.get("target_locations") or ["Remote"])[0]
    query = f"{role_str} {skill_str} {loc} jobs hiring now site:{host}"
    try:
        from agents.web_research_agent import _run_tavily, _parse_json_safely
        from utils.llm_client import get_llm
        # Respect missing key -> UNSUPPORTED
        import os
        if not os.getenv("TAVILY_API_KEY"):
            return [], "AUTH", "TAVILY_API_KEY not configured", 0, []
        try:
            results = _run_tavily(query, include_domains=[host])
        except TypeError:  # older helper without include_domains
            results = _run_tavily(query)
        # Keep only this source's own pages: other sites are covered by their own sources.
        bare = host.removeprefix("www.").split(".")[0]
        results = [r for r in (results or []) if isinstance(r, dict) and bare in urlparse(r.get("url") or "").netloc.lower()]
        provider_raw = len(results)
        if not results:
            return [], "NO_RESULTS", "Tavily returned 0 results", provider_raw, []
        # No-AI path first (PRD R6): single job pages read from their JobPosting data or
        # their search title. The model is only asked when this finds nothing.
        from core.services.search_results import jobs_from_results
        direct = jobs_from_results(results[:10], _http_get)
        if direct:
            out = []
            for j in direct[:15]:
                job = _dated(_to_job(j["title"], j["company"], j["url"], host, snippet=j["description_snippet"],
                                     location=j["location"], jd_text=j["jd_text"]), j.get("posted_at") or "")
                job["type"] = j.get("type", "fulltime")
                out.append(job)
            return out, "SUCCESS", None, provider_raw, []
        llm = get_llm()
        # Build LLM extraction like _extract_job_listings but capture provider_attempts
        # Replicate _extract_job_listings to keep observability
        results_text = "\n\n".join(
            f"[{i+1}] URL: {r.get('url', 'N/A')}\n"
            f"Title: {r.get('title', 'N/A')}\n"
            f"Snippet: {r.get('content', r.get('snippet', ''))[:400]}"
            for i, r in enumerate(results[:8])
        )
        system_prompt = """You are a job listing extractor.
Given raw search results, extract ONLY actual job postings (not articles or blogs).
Return a JSON array. Each object must have these exact keys:
{
  "title": "Job title",
  "company": "Company name",
  "location": "City or Remote",
  "url": "Direct job URL",
  "source": "linkedin|internshala|naukri|wellfound|other",
  "type": "fulltime|internship|contract",
  "hr_email": null,
  "description_snippet": "1-2 sentence summary of the role",
  "required_skills": ["skill1", "skill2"]
}
If you cannot extract a real job listing from a result, skip it.
Return ONLY the JSON array, no other text."""
        try:
            from langchain_core.messages import SystemMessage, HumanMessage
            messages = [SystemMessage(content=system_prompt), HumanMessage(content=f"Extract job listings from these results:\n\n{results_text}")]
        except Exception:
            messages = [{"role": "system", "content": system_prompt}, {"role": "user", "content": f"Extract job listings from these results:\n\n{results_text}"}]
        try:
            response = llm.invoke(messages, max_tokens=4000)
        except Exception:
            response = llm.invoke(messages)
        raw_json = getattr(response, "content", str(response)).strip() if hasattr(response, "content") else str(response).strip()
        provider_attempts = getattr(response, "provider_attempts", [])
        if not raw_json:
            logger.warning("[search_adapter] empty model response from %s (%d raw results)", host, provider_raw)
            return [], "PROVIDER_ERROR", "Empty model response", provider_raw, provider_attempts
        listings = _parse_json_safely(raw_json)
        if not listings:
            if _looks_like_empty_json(raw_json):
                return [], "NO_RESULTS", "LLM extracted 0 jobs", provider_raw, provider_attempts
            logger.warning("[search_adapter] unparseable model output from %s: %d chars", host, len(raw_json))
            return [], "PARSER_ERROR", "LLM output could not be parsed", provider_raw, provider_attempts
        out = _grounded_listings(listings[:15], results[:8], host)
        if not out:
            logger.warning("[search_adapter] %d model listings from %s matched no search result URL; all dropped",
                           len(listings), host)
            return [], "NO_RESULTS", "Model listings matched no search result URL", provider_raw, provider_attempts
        return out, "SUCCESS", None, provider_raw, provider_attempts
    except Exception as e:
        # Preserve highest-confidence failure taxonomy without exposing secrets
        # Use gateway exception hierarchy when available, else fallback to message heuristics
        # Capture per-provider attempts if available
        _pa = getattr(e, "provider_attempts", [])
        if not isinstance(_pa, list):
            _pa = []
        try:
            from core.ai.errors import (
                RateLimitError as _RL, TimeoutError as _TO, AuthenticationError as _AE,
                PaymentRequiredError as _PAY, ProviderUnavailableError as _PU, sanitize_exception_message as _san,
            )
            safe = _san(str(e))[:500]
            if isinstance(e, _RL):
                return [], "RATE_LIMITED", safe, 0, _pa
            if isinstance(e, _TO):
                return [], "TIMEOUT", safe, 0, _pa
            if isinstance(e, _AE):
                return [], "AUTH", safe, 0, _pa
            if isinstance(e, _PAY):
                return [], "PAYMENT_REQUIRED", safe, 0, _pa
            if isinstance(e, _PU):
                # Distinguish rate-limit wrapped as ProviderUnavailable with 429 hint
                low = str(e).lower()
                if "429" in low or "rate" in low or "quota" in low:
                    return [], "RATE_LIMITED", safe, 0, _pa
                if "timeout" in low:
                    return [], "TIMEOUT", safe, 0, _pa
                if "402" in low or "payment" in low:
                    return [], "PAYMENT_REQUIRED", safe, 0, _pa
                return [], "PROVIDER_ERROR", safe, 0, _pa
        except Exception:
            pass
        # Fallback heuristics (do NOT infer RATE_LIMITED merely from multi-provider failure)
        try:
            from core.ai.errors import sanitize_exception_message as _san2
            safe2 = _san2(str(e))[:500]
        except Exception:
            safe2 = str(e)[:500]
        msg = str(e).lower()
        if "tavily" in msg and "api key" in msg:
            return [], "AUTH", safe2, 0, _pa
        if "timeout" in msg:
            return [], "TIMEOUT", safe2, 0, _pa
        if "rate" in msg and ("429" in msg or "quota" in msg or "rate limit" in msg):
            return [], "RATE_LIMITED", safe2, 0, _pa
        if "402" in msg or "payment" in msg:
            return [], "PAYMENT_REQUIRED", safe2, 0, _pa
        if "auth" in msg or "401" in msg or "403" in msg:
            return [], "AUTH", safe2, 0, _pa
        # Generic provider/availability without stronger evidence
        if "connection" in msg or "provider" in msg or "unavailable" in msg or "5" in msg:
            # If insufficient evidence for RATE_LIMITED/TIMEOUT/AUTH, use PROVIDER_ERROR
            if "all ai providers unavailable" in msg:
                # Ambiguous multi-provider exhaustion — keep as PROVIDER_ERROR (not RATE_LIMITED) per spec
                return [], "PROVIDER_ERROR", safe2, 0, _pa
            return [], "PROVIDER_ERROR", safe2, 0, _pa
        return [], "UNKNOWN", safe2, 0, _pa

def dispatch(source, profile: dict | None = None, resume_data: dict | None = None) -> Tuple[list[dict], str, str | None, int, list]:
    """Dispatch to correct adapter based on source.adapter / source_type. Returns (jobs, cat, err, provider_raw, provider_attempts)."""
    def _norm(res):
        # Normalize adapter result to 5-tuple (jobs, cat, err, provider_raw, provider_attempts) for backward compat with mocks returning 3/4-tuple
        if isinstance(res, tuple):
            if len(res) == 5:
                return res  # type: ignore
            if len(res) == 4:
                jobs, cat, err, pr = res  # type: ignore
                return (jobs, cat, err, pr, [])
            if len(res) == 3:
                jobs, cat, err = res  # type: ignore
                # provider_raw best effort: len(jobs) if success else 0
                try:
                    pr = len(jobs) if isinstance(jobs, list) and cat in ("SUCCESS", "NO_RESULTS") else 0
                except Exception:
                    pr = 0
                return (jobs, cat, err, pr, [])
        # fallback
        return ([], "UNKNOWN", "Invalid adapter result", 0, [])
    adapter = (source.adapter or "").lower()
    if "githublist" in adapter:
        return _norm(github_list_adapter(source, profile, resume_data))
    if "fresherflow" in adapter:
        return _norm(fresherflow_adapter(source, profile, resume_data))
    if "hirastra" in adapter or (source.source_type or "").lower() == "hirastra":
        return _norm(hirastra_adapter(source, profile, resume_data))
    if "jobspy" in adapter:
        return _norm(jobspy_adapter(source, profile, resume_data))
    if "search" in adapter:
        return _norm(search_adapter(source, profile or {}, resume_data))
    if "scrapling" in adapter:
        return _norm(scrapling_http_adapter(source, profile or {}, resume_data))
    if "rss" in adapter:
        return _norm(rss_adapter(source))
    if "json" in adapter:
        return _norm(json_adapter(source))
    if "ats" in adapter:
        return _norm(ats_adapter(source, profile, resume_data))
    if "generic" in adapter or "html" in adapter:
        return _norm(generic_html_adapter(source))
    # fallback by source_type
    st = (source.source_type or "").lower()
    if st == "rss":
        return _norm(rss_adapter(source))
    if st == "json":
        return _norm(json_adapter(source))
    if st == "ats":
        return _norm(ats_adapter(source, profile, resume_data))
    if st in ("github_list", "githublist"):
        return _norm(github_list_adapter(source, profile, resume_data))
    if st == "fresherflow":
        return _norm(fresherflow_adapter(source, profile, resume_data))
    if st == "jobspy":
        return _norm(jobspy_adapter(source, profile, resume_data))
    if st == "search":
        return _norm(search_adapter(source, profile or {}, resume_data))
    if st == "scrapling":
        return _norm(scrapling_http_adapter(source, profile or {}, resume_data))
    return _norm(generic_html_adapter(source))

def _mode_to_adapter(mode: str) -> str:
    m = (mode or "AUTO").upper()
    if m == "HTML":
        return "GenericHTMLAdapter"
    if m == "RSS":
        return "RSSAdapter"
    if m == "JSON":
        return "JSONAdapter"
    if m == "ATS":
        return "ATSAdapter"
    if m == "SEARCH":
        return "SearchAdapter"
    if m == "SCRAPLING_HTTP":
        return "ScraplingHTTPAdapter"
    if m == "PLAYWRIGHT":
        return "PlaywrightAdapter"
    if m == "GITHUB_LIST":
        return "GitHubListAdapter"
    if m == "FRESHERFLOW":
        return "FresherFlowAdapter"
    if m == "HIRASTRA":
        return "HirastraAdapter"
    if m == "JOBSPY":
        return "JobSpyAdapter"
    return "GenericHTMLAdapter"

def dispatch_with_policy(source, profile: dict | None = None, resume_data: dict | None = None) -> tuple[list[dict], str, str | None, str, bool, str | None, int, list]:
    """
    Source-aware dispatch (010): uses source_role/primary_mode/direct_fetch_allowed/search_discovery_allowed.
    Returns (jobs, failure_category, error, actual_mode, fallback_used, primary_failure, provider_raw_count, provider_attempts)
    Truthful mode, no hidden fallback. provider_raw_count is raw Tavily count for SEARCH, or raw feed count for others.
    provider_attempts is list of {provider, attempts, final_category} for observability.
    """
    # Determine policy (fallback to derived if DB columns missing)
    try:
        role = getattr(source, "source_role", "UNKNOWN") or "UNKNOWN"
        primary = getattr(source, "primary_mode", "AUTO") or "AUTO"
        direct_allowed = bool(getattr(source, "direct_fetch_allowed", True))
        search_allowed = bool(getattr(source, "search_discovery_allowed", True))
    except Exception:
        role, primary, direct_allowed, search_allowed = "UNKNOWN", "AUTO", True, True

    # Normalize primary
    primary = primary.upper() if isinstance(primary, str) else "AUTO"
    if primary == "AUTO":
        # Auto: infer from role/source_type
        if role == "JOB_BOARD":
            primary = "SEARCH"
        elif role == "ATS":
            primary = "ATS"
        elif role == "FEED":
            # FEED could be RSS or JSON, keep original adapter's mode
            primary = (getattr(source, "source_type", "") or "RSS").upper()
            if primary not in ("RSS","JSON"):
                primary = "RSS"
        elif role == "EMPLOYER":
            primary = "HTML"
        else:
            # CUSTOM/UNKNOWN: try HTML if direct allowed, else SEARCH
            primary = "HTML" if direct_allowed else "SEARCH"

    # If direct disallowed and primary is direct mode, switch to SEARCH if allowed
    if not direct_allowed and primary in ("HTML","PLAYWRIGHT"):
        if search_allowed:
            primary = "SEARCH"
        else:
            return [], "ROBOTS_DISALLOWED", "Direct fetch disabled by policy", primary, False, None, 0, []

    # If search disallowed and primary is SEARCH, and direct not allowed -> UNSUPPORTED
    if not search_allowed and primary == "SEARCH" and not direct_allowed:
        return [], "UNSUPPORTED", "Search discovery disabled by policy", primary, False, None, 0, []

    # Choose adapter for primary
    primary_adapter = _mode_to_adapter(primary)
    # Build a temporary source-like object with overridden adapter for dispatch
    class _Tmp:
        pass
    tmp = _Tmp()
    tmp.url = source.url
    tmp.host = getattr(source, "host", "")
    tmp.name = getattr(source, "name", "")
    tmp.adapter = primary_adapter
    tmp.source_type = primary.lower()
    # Execute primary — dispatch now returns (jobs, cat, err, provider_raw, provider_attempts)
    _r = dispatch(tmp, profile, resume_data)  # type: ignore
    if isinstance(_r, tuple) and len(_r) == 5:
        jobs, cat, err, provider_raw, provider_attempts = _r  # type: ignore
    elif isinstance(_r, tuple) and len(_r) == 4:
        jobs, cat, err, provider_raw = _r  # type: ignore
        provider_attempts = []
    elif isinstance(_r, tuple) and len(_r) == 3:
        jobs, cat, err = _r  # type: ignore
        provider_raw = len(jobs) if isinstance(jobs, list) and cat in ("SUCCESS", "NO_RESULTS") else 0
        provider_attempts = []
    else:
        jobs, cat, err, provider_raw, provider_attempts = [], "UNKNOWN", "Invalid dispatch result", 0, []
    actual_mode = primary
    fallback_used = False
    primary_failure = None

    # Fallback only if primary failed and search fallback explicitly allowed and primary was direct/structured
    if cat not in ("SUCCESS","NO_RESULTS") or not jobs:
        # Consider fallback only for meaningful failures, not for NO_RESULTS (which is not failure)
        should_fallback = False
        if cat in ("PARSER_ERROR","HTTP_ERROR","BLOCKED","ROBOTS_DISALLOWED","TIMEOUT","NETWORK","UNKNOWN","UNSUPPORTED","AUTH","PAYMENT_REQUIRED","PROVIDER_ERROR"):
            should_fallback = True
        # Also fallback if SUCCESS but 0 jobs and primary was HTML with search allowed? But NO_RESULTS is not failure, don't fallback
        if should_fallback and search_allowed and primary in ("HTML","RSS","JSON","ATS","SCRAPLING_HTTP","PLAYWRIGHT") and cat != "NO_RESULTS":
            # Wellfound direct false already handled, so here direct was allowed but failed
            # Try SEARCH as fallback
            primary_failure = cat
            fallback_mode = "SEARCH"
            fallback_adapter = "SearchAdapter"
            tmp2 = _Tmp()
            tmp2.url = source.url
            tmp2.host = getattr(source, "host", "")
            tmp2.name = getattr(source, "name", "")
            tmp2.adapter = fallback_adapter
            tmp2.source_type = "search"
            _r2 = dispatch(tmp2, profile, resume_data)  # type: ignore
            if isinstance(_r2, tuple) and len(_r2) == 5:
                jobs2, cat2, err2, provider_raw2, provider_attempts2 = _r2  # type: ignore
            elif isinstance(_r2, tuple) and len(_r2) == 4:
                jobs2, cat2, err2, provider_raw2 = _r2  # type: ignore
                provider_attempts2 = []
            elif isinstance(_r2, tuple) and len(_r2) == 3:
                jobs2, cat2, err2 = _r2  # type: ignore
                provider_raw2 = len(jobs2) if isinstance(jobs2, list) and cat2 in ("SUCCESS", "NO_RESULTS") else 0
                provider_attempts2 = []
            else:
                jobs2, cat2, err2, provider_raw2, provider_attempts2 = [], "UNKNOWN", "Invalid dispatch result", 0, []
            # Record fallback truthfully
            actual_mode = fallback_mode
            fallback_used = True
            provider_raw = provider_raw2
            provider_attempts = provider_attempts2
            # If fallback succeeded, return its result with fallback flag
            if cat2 in ("SUCCESS","NO_RESULTS"):
                return jobs2, cat2, err2, actual_mode, fallback_used, primary_failure, provider_raw, provider_attempts
            # If fallback also failed, return fallback result but preserve primary_failure
            return jobs2, cat2, err2, actual_mode, fallback_used, primary_failure, provider_raw, provider_attempts

    # No fallback, return primary result
    return jobs, cat, err, actual_mode, fallback_used, primary_failure, provider_raw, provider_attempts
