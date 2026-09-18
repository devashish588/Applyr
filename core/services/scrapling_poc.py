"""
Phase 19 POC — Isolated Scrapling self-hosted HTTP experiment.

NOT production. Nothing in the production discovery path imports this module.
Removable by deleting this file + tests/test_scrapling_poc.py (+ the
requirements.txt POC line) without affecting current discovery.

Scope: BuiltIn, Dice, Y Combinator public listing pages via Scrapling's plain
HTTP Fetcher ONLY. No browsers, no StealthyFetcher/DynamicFetcher, no proxies,
no CAPTCHA/auth bypass, no robots bypass. One request per source, no retries,
no crawling. No LLM. No database access (this module must never import db code).

Extraction strategy (deterministic, no invented CSS classes):
  1. schema.org JobPosting JSON-LD blocks (standard markup, all three sources
     are job boards and commonly embed it),
  2. Next.js __NEXT_DATA__ payload walk (Y Combinator pages are Next.js),
  3. anchor-pattern fallback on documented public URL shapes:
     builtin.com/job/<slug>/<id>, dice.com/job-detail/<id>,
     ycombinator.com company/job links.

Failure taxonomy reuses the production adapter vocabulary as plain strings:
SUCCESS, NO_RESULTS, TIMEOUT, HTTP_ERROR, BLOCKED, ROBOTS_DISALLOWED,
AUTH_REQUIRED, RATE_LIMITED, PARSER_ERROR, NETWORK, UNSUPPORTED, UNKNOWN.
"""
from __future__ import annotations

import json
import logging
import re
import time
from typing import Any
from urllib.parse import parse_qsl, unquote, urljoin, urlparse

# Reuse production conventions read-only: honest UA, robots gate, job contract.
# These imports do not modify production behavior.
from core.services.job_source_adapters import UA as _PROD_UA, _robots_allowed, _to_job

logger = logging.getLogger(__name__)

# Scrapling is a declared POC-only dependency (see requirements.txt).
# Only the plain HTTP Fetcher and the standalone parser are used here.
from scrapling.fetchers import Fetcher  # noqa: E402
from scrapling.parser import Selector  # noqa: E402

POC_TIMEOUT = 15
POC_MAX_JOBS = 20
POC_HOSTS = ("builtin.com", "dice.com", "ycombinator.com")

# Single neutral listing page per source (no personalized query, first page only).
POC_URLS = {
    "builtin.com": "https://builtin.com/jobs",
    "dice.com": "https://www.dice.com/jobs?q=software-engineer",
    "ycombinator.com": "https://www.ycombinator.com/jobs/role/software-engineer",
}

# Documented public URL shapes (Phase 17 evidence), used for anchor fallback only.
_HREF_PATTERNS = {
    "builtin.com": re.compile(r"/job/.+/\d+\s*$|/job/.+/\d+[?#]", re.I),
    "dice.com": re.compile(r"/job-detail/[0-9a-f-]{8,}", re.I),
    "ycombinator.com": re.compile(r"/jobs/|/companies/.+/jobs", re.I),
}

_BLOCK_WORDS = ("captcha", "access denied", "blocked", "are you a robot", "just a moment")

# Strict location grammar for card-context mining (deterministic format rules,
# NOT prose inference): "City, ST" with optional ", USA" (observed live form),
# or exact "Remote". Applied only to short text nodes / link parameters inside
# a single job card — never to long description text, never across cards.
# Workplace markers (Remote/Hybrid/In-Office) are accepted ONLY via the
# icon-anchored path (house-building icon), never via free-text scan.
_LOCATION_RE = re.compile(r"^[A-Z][A-Za-z.'\- ]{1,50}, [A-Z]{2}(, USA)?$")
_WORKPLACE_MARKERS = ("Remote", "Hybrid", "In-Office")
_CARD_TEXT_MAX = 40
_CARD_CLIMB_MAX = 6
_DESC_MIN = 40
_DESC_MAX = 1200


def _looks_like_location(text: str) -> bool:
    t = (text or "").strip()
    if not t or len(t) > _CARD_TEXT_MAX:
        return False
    if t.lower() == "remote":
        return True
    return bool(_LOCATION_RE.match(t))


def _strip_html(text: str, limit: int = 1200) -> str:
    return re.sub(r"<[^>]+>", " ", text or "")[:limit].strip()


def check_policy(url: str) -> tuple[bool, str]:
    """Policy gate: allowlisted POC host + robots.txt. Returns (allowed, reason)."""
    try:
        host = (urlparse(url).netloc or "").lower()
    except Exception:
        return False, "NOT_FETCHED: invalid URL"
    if host.startswith("www."):
        host = host[4:]
    if host not in POC_HOSTS:
        return False, f"NOT_FETCHED: {host} is outside the Phase 19 POC allowlist"
    try:
        if not _robots_allowed(url):
            return False, "NOT_FETCHED: robots.txt disallows this path for our UA"
    except Exception as e:
        return False, f"NOT_FETCHED: robots check failed ({e})"
    return True, "allowed"


def fetch_page(url: str, timeout: int = POC_TIMEOUT) -> dict:
    """Single conservative HTTP GET via Scrapling Fetcher. No retries, no proxy."""
    allowed, reason = check_policy(url)
    if not allowed:
        return {"ok": False, "status": 0, "html": "", "category": "ROBOTS_DISALLOWED"
                if "robots" in reason else "UNSUPPORTED",
                "error": reason, "duration_ms": 0, "requests": 0}
    t0 = time.time()
    try:
        # Honest Applyr UA (overrides generated headers); default Chrome TLS
        # impersonation is transport-level only — no stealth fetcher, no bypass.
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
        html = body.decode("utf-8", errors="replace") if isinstance(body, (bytes, bytearray)) else str(body or "")
    except Exception:
        html = ""
    if status == 429:
        return {"ok": False, "status": status, "html": "", "category": "RATE_LIMITED",
                "error": "HTTP 429 rate limited", "duration_ms": ms, "requests": 1}
    if status in (401, 403):
        low = html[:2000].lower()
        if any(w in low for w in _BLOCK_WORDS):
            return {"ok": False, "status": status, "html": "", "category": "BLOCKED",
                    "error": f"HTTP {status} access blocked (no bypass attempted)",
                    "duration_ms": ms, "requests": 1}
        return {"ok": False, "status": status, "html": "", "category": "AUTH_REQUIRED",
                "error": f"HTTP {status} requires authentication (not attempted)",
                "duration_ms": ms, "requests": 1}
    if status != 200 or not html or len(html.strip()) < 80:
        return {"ok": False, "status": status, "html": "", "category": "HTTP_ERROR" if status != 200 else "NO_RESULTS",
                "error": f"HTTP {status} empty/unusable body", "duration_ms": ms, "requests": 1}
    return {"ok": True, "status": status, "html": html, "category": "SUCCESS",
            "error": None, "duration_ms": ms, "requests": 1}


def _as_selector(html_or_page) -> Any:
    if isinstance(html_or_page, str):
        return Selector(html_or_page)
    return html_or_page


def _jobposting_dicts(obj: Any):
    """Yield dicts that look like schema.org JobPosting from parsed JSON-LD."""
    if isinstance(obj, dict):
        t = obj.get("@type") or obj.get("type")
        types = [t] if isinstance(t, str) else (t if isinstance(t, list) else [])
        if any("jobposting" in str(x).lower() for x in types):
            yield obj
        for v in obj.values():
            yield from _jobposting_dicts(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _jobposting_dicts(v)


def _location_str(loc: Any) -> str:
    if not loc:
        return "Remote"
    if isinstance(loc, str):
        return loc.strip()[:200] or "Remote"
    if isinstance(loc, dict):
        addr = loc.get("address", loc)
        if isinstance(addr, dict):
            parts = [addr.get("addressLocality"), addr.get("addressRegion"), addr.get("addressCountry")]
            s = ", ".join(p for p in parts if p)
            return s[:200] or "Remote"
        if isinstance(addr, str) and addr.strip():
            return addr.strip()[:200]
        name = loc.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()[:200]
    return "Remote"


def _company_str(org: Any, fallback: str) -> str:
    if isinstance(org, dict):
        name = org.get("name")
        if isinstance(name, str) and name.strip():
            return name.strip()[:200]
    elif isinstance(org, str) and org.strip():
        return org.strip()[:200]
    return fallback


def extract_jsonld(sel: Any, base_url: str, host: str, limit: int = POC_MAX_JOBS) -> list[dict]:
    """Strategy 1: schema.org JobPosting JSON-LD. No site-specific selectors."""
    jobs: list[dict] = []
    try:
        scripts = sel.css('script[type="application/ld+json"]')
    except Exception:
        return jobs
    for script in scripts:
        try:
            txt = script.text
        except Exception:
            continue
        if not txt or "JobPosting" not in txt:
            continue
        try:
            data = json.loads(txt)
        except Exception:
            continue
        for jp in _jobposting_dicts(data):
            if not isinstance(jp, dict):
                continue
            title = str(jp.get("title") or jp.get("name") or "").strip()
            if not title:
                continue
            link = str(jp.get("url") or "").strip() or base_url
            if link.startswith("/"):
                link = urljoin(base_url, link)
            desc = _strip_html(str(jp.get("description") or ""))
            jobs.append(_to_job(title[:200], _company_str(jp.get("hiringOrganization"), host.title()),
                                link, host, snippet=desc, location=_location_str(jp.get("jobLocation")),
                                jd_text=desc))
            if len(jobs) >= limit:
                return jobs
    return jobs


def _walk_next_data(obj: Any):
    """Yield job-like dicts from a Next.js __NEXT_DATA__ payload (YC pages)."""
    if isinstance(obj, dict):
        keys = {str(k).lower() for k in obj.keys()}
        has_title = bool(keys & {"title", "position", "role", "jobtitle"})
        has_co = bool(keys & {"company", "companyname", "startup", "organization"})
        if has_title and has_co:
            yield obj
        for v in obj.values():
            yield from _walk_next_data(v)
    elif isinstance(obj, list):
        for v in obj:
            yield from _walk_next_data(v)


def extract_next_data(sel: Any, base_url: str, host: str, limit: int = POC_MAX_JOBS) -> list[dict]:
    """Strategy 2: Next.js __NEXT_DATA__ walk. Convention-based, no CSS classes."""
    jobs: list[dict] = []
    try:
        txt = sel.css("#__NEXT_DATA__::text").get()
    except Exception:
        return jobs
    if not txt:
        return jobs
    try:
        data = json.loads(txt)
    except Exception:
        return jobs
    for cand in _walk_next_data(data):
        title = str(cand.get("title") or cand.get("position") or cand.get("role") or "").strip()
        co = cand.get("company") or cand.get("companyName") or cand.get("startup") or {}
        company = co if isinstance(co, str) else str(co.get("name") or co.get("slug") or "").strip()
        if not title or not company:
            continue
        link = str(cand.get("url") or cand.get("applyUrl") or cand.get("link") or "").strip() or base_url
        if link.startswith("/"):
            link = urljoin(base_url, link)
        loc = cand.get("location") or cand.get("city")
        if isinstance(loc, list):
            loc = ", ".join(str(x) for x in loc[:3])
        desc = _strip_html(str(cand.get("description") or cand.get("snippet") or ""))
        jobs.append(_to_job(title[:200], company[:200], link, host, snippet=desc,
                            location=str(loc or "Remote")[:200], jd_text=desc))
        if len(jobs) >= limit:
            return jobs
    return jobs


def extract_anchors(sel: Any, base_url: str, host: str, limit: int = POC_MAX_JOBS) -> list[dict]:
    """Strategy 3: anchors matching documented public job-URL shapes. Title+URL only."""
    jobs: list[dict] = []
    pattern = _HREF_PATTERNS.get(host)
    if pattern is None:
        return jobs
    seen: set[str] = set()
    try:
        anchors = sel.css("a[href]")
    except Exception:
        return jobs
    for a in anchors:
        try:
            href = (a.attrib.get("href") or "").strip()
        except Exception:
            continue
        if not href or not pattern.search(href):
            continue
        abs_url = urljoin(base_url, href).split("#")[0]
        if abs_url in seen:
            continue
        seen.add(abs_url)
        try:
            title = re.sub(r"\s+", " ", (a.text or "")).strip()
        except Exception:
            title = ""
        if len(title) < 8 or len(title) > 200:
            continue
        jobs.append(_to_job(title, host.title(), abs_url, host, snippet=title, jd_text=title))
        if len(jobs) >= limit:
            return jobs
    return jobs


def _count_job_anchors(node: Any, host: str) -> int:
    pattern = _HREF_PATTERNS.get(host)
    if pattern is None:
        return 0
    try:
        anchors = node.css("a[href]")
    except Exception:
        return 0
    n = 0
    for a in anchors:
        try:
            href = (a.attrib.get("href") or "").strip()
        except Exception:
            continue
        if href and pattern.search(href):
            n += 1
    return n


def _card_container(anchor: Any, host: str) -> Any | None:
    """Highest ancestor still containing exactly one job anchor.

    Structural only (no class names): counts are non-decreasing while climbing,
    so the first ancestor with >1 job anchor stops the climb. The result is the
    smallest subtree holding this card's metadata without neighbor bleed.
    Returns None when even the anchor's parent already mixes cards.
    """
    node = anchor
    best = None
    for _ in range(_CARD_CLIMB_MAX):
        try:
            parent = node.parent
        except Exception:
            break
        if parent is None:
            break
        try:
            if parent is node:
                break
        except Exception:
            break
        if _count_job_anchors(parent, host) == 1:
            best = parent
            node = parent
        else:
            break
    return best


def _humanize_slug(segment: str) -> str:
    seg = (segment or "").strip().strip("/")
    seg = re.sub(r"[-_ ]?\d{3,}$", "", seg)  # trailing posting id, if any
    words = [w for w in re.split(r"[-_]+", seg) if w]
    name = " ".join(words).strip()
    return name.title() if len(name) >= 2 else ""


def _company_from_card(card: Any) -> str:
    """Company via stable /company/ link relationship. Prefers the link's own
    text (page evidence); falls back to the slug humanized. Empty when absent."""
    try:
        anchors = card.css("a[href]")
    except Exception:
        return ""
    for a in anchors:
        try:
            href = (a.attrib.get("href") or "").strip()
        except Exception:
            continue
        low = href.lower()
        if "/company/" not in low:
            continue
        try:
            link_text = re.sub(r"\s+", " ", (a.text or "")).strip()
        except Exception:
            link_text = ""
        if len(link_text) < 2:
            # Company anchors wrap spans/img on live cards; gather descendant text.
            try:
                parts = [t.strip() for t in a.css("::text").getall() if (t or "").strip()]
                link_text = re.sub(r"\s+", " ", " ".join(parts)).strip()
            except Exception:
                pass
        if len(link_text) >= 2:
            return link_text[:200]
        try:
            seg = [s for s in urlparse(href).path.split("/") if s][-1]
        except Exception:
            continue
        name = _humanize_slug(seg)
        if name:
            return name[:200]
    return ""


def _icon_marked_text(card: Any, icon_fragment: str) -> str:
    """Marker span associated with an <i> icon whose class contains
    icon_fragment (observed: fa-location-dot -> geo span, fa-house-building
    -> workplace marker). Checks the icon's parent then grandparent: the level
    qualifies only when it holds exactly one non-empty span (<=40 chars), so a
    wider container with several spans is rejected as ambiguous rather than
    leaking a neighbor's text. '' when absent."""
    try:
        icons = card.css("i")
    except Exception:
        return ""
    for ic in icons:
        try:
            cls = ic.attrib.get("class") or ""
        except Exception:
            continue
        if icon_fragment not in cls:
            continue
        node = ic
        for _ in range(2):
            try:
                parent = node.parent
            except Exception:
                break
            if parent is None:
                break
            try:
                if parent is node:
                    break
            except Exception:
                break
            node = parent
            try:
                texts = []
                for sp in node.css("span"):
                    try:
                        t = re.sub(r"\s+", " ", (sp.text or "")).strip()
                    except Exception:
                        continue
                    if t:
                        texts.append(t)
            except Exception:
                break
            if len(texts) == 1 and len(texts[0]) <= 40:
                return texts[0][:200]
            if len(texts) != 0:
                break
    return ""


def _job_id_of(anchor: Any, href: str) -> str:
    """Posting id from the anchor's tracking attribute or URL slug suffix."""
    try:
        did = ((anchor.attrib.get("data-builtin-track-job-id") or "").strip())
    except Exception:
        did = ""
    if did and did.isdigit():
        return did
    m = re.search(r"-(\d{3,})/?\s*$", href or "")
    return m.group(1) if m else ""


def _description_from_card(card: Any, job_id: str) -> str:
    """Listing-page description from the card's data-job-id collapse section.

    Association is exact (div[data-job-id] == posting id); the text is the
    shortest substantive (>=40 chars) descendant node, which selects the real
    description over longer containers. '' when absent. No detail pages.
    """
    if not job_id:
        return ""
    try:
        divs = card.css("div")
    except Exception:
        return ""
    best = ""
    for d in divs:
        try:
            jid = (d.attrib.get("data-job-id") or "").strip()
        except Exception:
            continue
        if jid != job_id:
            continue
        try:
            nodes = d.css("*")
        except Exception:
            continue
        for el in nodes:
            try:
                tag = (getattr(el, "tag", "") or "").lower()
                if tag in ("script", "style", "noscript", "button"):
                    continue
                t = re.sub(r"\s+", " ", (el.text or "")).strip()
            except Exception:
                continue
            if _DESC_MIN <= len(t) <= _DESC_MAX and (not best or len(t) < len(best)):
                best = t
    return _strip_html(best, _DESC_MAX) if best else ""


def _location_from_card(card: Any, skip_text: str = "") -> str:
    """Location via observed structural signals, strongest first. '' when absent.

    Contract (live evidence 2026-09-11):
      geo span after fa-location-dot icon -> exact text ("Cedar Falls, IA, USA")
      workplace span after fa-house-building icon -> Remote/Hybrid/In-Office
      link query/path values matching the strict grammar
      short card text nodes matching the strict grammar
    Never prose inference; never cross-card; never a default "Remote".
    """
    geo = _icon_marked_text(card, "fa-location-dot")
    if geo and (_LOCATION_RE.match(geo) or geo.lower() == "remote"):
        return geo[:200]
    marker = _icon_marked_text(card, "fa-house-building")
    if marker in _WORKPLACE_MARKERS:
        return marker
    if marker.strip().lower() == "remote":
        return "Remote"
    seen: list[str] = []
    try:
        anchors = card.css("a[href]")
    except Exception:
        anchors = []
    for a in anchors:
        try:
            href = (a.attrib.get("href") or "").strip()
        except Exception:
            continue
        if not href:
            continue
        try:
            parts = urlparse(href)
            cands: list[str] = []
            for _, v in parse_qsl(parts.query or ""):
                cands.append(unquote(v or ""))
            cands.extend(unquote(s) for s in parts.path.split("/") if s)
        except Exception:
            continue
        for c in cands:
            if c and _looks_like_location(c):
                return c.strip()[:200]
    try:
        nodes = card.css("*")
    except Exception:
        return ""
    skip = (skip_text or "").strip()
    for el in nodes:
        try:
            tag = (getattr(el, "tag", "") or "").lower()
        except Exception:
            tag = ""
        if tag in ("script", "style", "noscript"):
            continue
        try:
            txt = re.sub(r"\s+", " ", (el.text or "")).strip()
        except Exception:
            continue
        if not txt or len(txt) > _CARD_TEXT_MAX or txt == skip:
            continue
        if _looks_like_location(txt):
            seen.append(txt)
    return seen[0][:200] if seen else ""


def _jsonld_by_url(sel: Any) -> dict[str, dict]:
    """Map absolute job URL -> (company, location, description) from JSON-LD."""
    out: dict[str, dict] = {}
    try:
        scripts = sel.css('script[type="application/ld+json"]')
    except Exception:
        return out
    for script in scripts:
        try:
            txt = script.text
        except Exception:
            continue
        if not txt or "JobPosting" not in txt:
            continue
        try:
            data = json.loads(txt)
        except Exception:
            continue
        for jp in _jobposting_dicts(data):
            if not isinstance(jp, dict):
                continue
            link = str(jp.get("url") or "").strip()
            if not link:
                continue
            out[link.rstrip("/")] = {
                "company": _company_str(jp.get("hiringOrganization"), ""),
                "location": _location_str(jp.get("jobLocation")) if jp.get("jobLocation") else "",
                "desc": _strip_html(str(jp.get("description") or "")),
            }
    return out


def extract_builtin_card(sel: Any, base_url: str, host: str, limit: int = POC_MAX_JOBS) -> list[dict]:
    """BuiltIn card-context extractor: title+URL anchors enriched within their
    own single-anchor card container (company link, location grammar, JSON-LD
    associated by exact URL). Richer-context occurrences win across duplicates;
    URL-deduped. No class selectors, no prose inference."""
    pattern = _HREF_PATTERNS.get(host)
    if pattern is None:
        return []
    ld_map = _jsonld_by_url(sel)
    try:
        anchors = sel.css("a[href]")
    except Exception:
        return []
    scored: list[tuple[int, int, Any, str]] = []  # (richness, order, anchor, abs_url)
    seen_order: dict[str, int] = {}
    for order, a in enumerate(anchors):
        try:
            href = (a.attrib.get("href") or "").strip()
        except Exception:
            continue
        if not href or not pattern.search(href):
            continue
        abs_url = urljoin(base_url, href).split("#")[0]
        if abs_url in seen_order:
            continue
        seen_order[abs_url] = order
        try:
            title = re.sub(r"\s+", " ", (a.text or "")).strip()
        except Exception:
            title = ""
        if len(title) < 8 or len(title) > 200:
            continue
        card = _card_container(a, host)
        richness = 0
        company = ""
        location = ""
        if card is not None:
            company = _company_from_card(card)
            location = _location_from_card(card, skip_text=title)
            richness = (1 if company else 0) + (1 if location else 0)
        scored.append((richness, order, a, abs_url))
    # Richer context first (stable: document order breaks ties), then URL-dedupe.
    scored.sort(key=lambda t: (-t[0], t[1]))
    jobs: list[dict] = []
    done: set[str] = set()
    for _, _, a, abs_url in scored:
        if abs_url in done:
            continue
        done.add(abs_url)
        try:
            title = re.sub(r"\s+", " ", (a.text or "")).strip()
        except Exception:
            title = ""
        card = _card_container(a, host)
        company = ""
        location = ""
        desc = ""
        if card is not None:
            company = _company_from_card(card)
            location = _location_from_card(card, skip_text=title)
            try:
                href = (a.attrib.get("href") or "").strip()
            except Exception:
                href = ""
            desc = _description_from_card(card, _job_id_of(a, href))
        hit = ld_map.get(abs_url.rstrip("/"))
        if hit:
            if hit.get("company"):
                company = hit["company"]
            if hit.get("location"):
                location = hit["location"]
            if hit.get("desc"):
                desc = hit["desc"]
        if not company:
            company = host.title()
        # location "" when no structural evidence (never a default "Remote").
        jobs.append(_to_job(title[:200], company[:200], abs_url, host, snippet=desc or title,
                            location=(location or "")[:200], jd_text=desc or title))
        if len(jobs) >= limit:
            break
    return jobs


def _pagination_hint(sel: Any) -> str:
    """Inspect (never follow) pagination affordances on the fetched page."""
    try:
        if sel.css('a[rel="next"]'):
            return "SUPPORTED"
        hrefs = [(a.attrib.get("href") or "") for a in sel.css("a[href]")]
    except Exception:
        return "UNKNOWN"
    joined = " ".join(hrefs).lower()
    if "page=" in joined or "/page/" in joined or "/p2" in joined:
        return "SUPPORTED"
    return "UNKNOWN"


_PARSERS = {
    "builtin.com": (extract_jsonld, extract_builtin_card, extract_anchors),
    "dice.com": (extract_jsonld, extract_anchors),
    "ycombinator.com": (extract_next_data, extract_jsonld, extract_anchors),
}


def parse_page(host: str, html_or_page: Any, base_url: str) -> tuple[list[dict], dict]:
    """Run the host's deterministic strategy chain. Returns (jobs, strategy_info)."""
    sel = _as_selector(html_or_page)
    strategies = _PARSERS.get(host, (extract_jsonld, extract_anchors))
    for fn in strategies:
        try:
            jobs = fn(sel, base_url, host)
        except Exception as e:
            logger.warning("[scrapling_poc] %s %s failed: %s", host, fn.__name__, e)
            continue
        if jobs:
            return jobs, {"strategy": fn.__name__, "pagination": _pagination_hint(sel)}
    try:
        pagination = _pagination_hint(sel)
    except Exception:
        pagination = "UNKNOWN"
    return [], {"strategy": "none", "pagination": pagination}


def find_next_page(html_or_page: Any, base_url: str) -> str | None:
    """Return the absolute next-page URL from rel=next (observed affordance).

    Inspection only — the caller decides whether to fetch (bounded proof:
    at most one next page). None when unavailable.
    """
    try:
        sel = _as_selector(html_or_page)
        for a in sel.css('a[rel="next"]'):
            try:
                href = (a.attrib.get("href") or "").strip()
            except Exception:
                continue
            if href:
                return urljoin(base_url, href)
    except Exception:
        pass
    return None


def _empty_result(host: str, url: str, cat: str, err: str) -> dict:
    return {"host": host, "url": url, "fetched": False, "jobs": [], "raw_count": 0,
            "failure_category": cat, "error": err,
            "actual_strategy": "none", "pagination": "UNKNOWN",
            "requests": 0, "duration_ms": 0, "pages_fetched": 0,
            "duplicates_across_pages": 0,
            "adaptive": "NOT REQUIRED FOR POC", "llm": "not used"}


def _run_pages(host: str, max_pages: int = 1) -> dict:
    """Bounded acquisition: page 1 plus at most one next page. No crawling."""
    max_pages = max(1, min(int(max_pages or 1), 2))
    host = (host or "").lower()
    url = POC_URLS.get(host)
    if not url:
        return _empty_result(host, "", "UNSUPPORTED", f"NOT_FETCHED: {host} not in POC scope")
    first = fetch_page(url)
    if not first["ok"]:
        out = _empty_result(host, url, first["category"], first["error"])
        out["requests"] = first["requests"]
        out["duration_ms"] = first["duration_ms"]
        return out
    jobs, info = parse_page(host, first["html"], url)
    by_url: dict[str, dict] = {}
    for j in jobs:
        by_url.setdefault(str(j.get("url") or ""), j)
    pages_fetched = 1
    dup_across = 0
    total_ms = first["duration_ms"]
    total_req = first["requests"]
    strategy = info.get("strategy", "unknown")
    pagination = info.get("pagination", "UNKNOWN")
    if max_pages >= 2:
        nxt = find_next_page(first["html"], url)
        if nxt:
            second = fetch_page(nxt)
            total_req += second["requests"]
            total_ms += second["duration_ms"]
            if second["ok"]:
                pages_fetched = 2
                jobs2, info2 = parse_page(host, second["html"], nxt)
                for j in jobs2:
                    u = str(j.get("url") or "")
                    if u in by_url:
                        dup_across += 1
                    else:
                        by_url[u] = j
                strategy = f"{strategy}+{info2.get('strategy', 'unknown')}"
                pagination = info2.get("pagination", pagination)
    merged = list(by_url.values())
    if not merged:
        return {"host": host, "url": url, "fetched": True, "jobs": [], "raw_count": 0,
                "failure_category": "NO_RESULTS", "error": "strategies found 0 candidates",
                "actual_strategy": "none", "pagination": pagination,
                "requests": total_req, "duration_ms": total_ms,
                "pages_fetched": pages_fetched, "duplicates_across_pages": dup_across,
                "adaptive": "NOT REQUIRED FOR POC",
                "llm": "LLM MAY BE REQUIRED: deterministic strategies found no candidates on a fetched page"}
    return {"host": host, "url": url, "fetched": True, "jobs": merged, "raw_count": len(merged),
            "failure_category": "SUCCESS", "error": None,
            "actual_strategy": strategy, "pagination": pagination,
            "requests": total_req, "duration_ms": total_ms,
            "pages_fetched": pages_fetched, "duplicates_across_pages": dup_across,
            "adaptive": "NOT REQUIRED FOR POC", "llm": "not used"}


def run_poc(host: str) -> dict:
    """One controlled acquisition for a POC host. No retries, no crawling, no DB."""
    return _run_pages(host, 1)


def run_poc_paginated(host: str) -> dict:
    """Bounded pagination proof: page 1 plus at most one next page. No DB."""
    return _run_pages(host, 2)


def measure_quality(jobs: list[dict], host: str) -> dict:
    """Field-completeness rates with documented default-exclusion rules.

    company counts when not a contract default; location counts when it carries
    structural evidence: strict-grammar hit (incl. ", USA" form) or an explicit
    Remote/Hybrid/In-Office marker. "" (no evidence) never counts — so unlike
    the Phase 20 metric, a genuine explicit Remote now counts as present while
    unevidenced defaults cannot inflate the rate.
    description counts when substantive (>=40 chars).
    """
    def _loc_present(v: Any) -> bool:
        s = str(v or "").strip()
        if not s:
            return False
        return bool(_looks_like_location(s)) or s in _WORKPLACE_MARKERS
    n = len(jobs) or 1
    t = sum(1 for j in jobs if (j.get("title") or "") and j["title"] != "Unknown Role")
    u = sum(1 for j in jobs if str(j.get("url") or "").lower().startswith(("http://", "https://")))
    c = sum(1 for j in jobs if (j.get("company") or "") not in ("", "Company unknown", (host or "").title()))
    loc = sum(1 for j in jobs if _loc_present(j.get("location")))
    d = sum(1 for j in jobs if len((j.get("jd_text") or "")) >= 40)
    return {"n": len(jobs), "title": round(t / n, 3), "url": round(u / n, 3),
            "company": round(c / n, 3), "location": round(loc / n, 3), "description": round(d / n, 3)}
