"""Read schema.org JobPosting data from a job page, no AI (PRD phase 2, R6).

Most job pages (company sites, ATS hosts, many boards) embed a JSON-LD
JobPosting block for Google for Jobs. It carries the title, company, location,
posting date, closing date and description, so a search result can become a
job without asking a model to read it.
"""
from __future__ import annotations

import html as html_lib
import json
import re
from datetime import datetime, timezone

_LD = re.compile(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.S | re.I)
_TAGS = re.compile(r"<[^>]+>")


def _walk(node):
    if isinstance(node, list):
        for n in node:
            yield from _walk(n)
    elif isinstance(node, dict):
        t = node.get("@type")
        if t == "JobPosting" or (isinstance(t, list) and "JobPosting" in t):
            yield node
        for key in ("@graph", "mainEntity", "itemListElement", "item"):
            if key in node:
                yield from _walk(node[key])


def _text(v) -> str:
    if isinstance(v, dict):
        v = v.get("name") or v.get("value") or ""
    s = html_lib.unescape(html_lib.unescape(str(v or "")))
    return re.sub(r"\s+", " ", _TAGS.sub(" ", s)).strip()


def _location(p: dict) -> str:
    if str(p.get("jobLocationType") or "").upper() == "TELECOMMUTE":
        req = p.get("applicantLocationRequirements")
        reqs = req if isinstance(req, list) else [req] if req else []
        where = ", ".join(_text(r) for r in reqs if _text(r))
        return f"Remote ({where})" if where else "Remote"
    locs = p.get("jobLocation")
    out = []
    for loc in (locs if isinstance(locs, list) else [locs] if locs else []):
        addr = (loc or {}).get("address") if isinstance(loc, dict) else None
        if isinstance(addr, dict):
            parts = [_text(addr.get(k)) for k in ("addressLocality", "addressRegion", "addressCountry")]
            s = ", ".join(dict.fromkeys(x for x in parts if x))
        else:
            s = _text(addr or loc)
        if s and s not in out:
            out.append(s)
    return "; ".join(out[:3])


def _expired(valid_through, now: datetime) -> bool:
    if not valid_through:
        return False
    try:
        d = datetime.fromisoformat(str(valid_through).replace("Z", "+00:00"))
    except ValueError:
        return False
    return (d if d.tzinfo else d.replace(tzinfo=timezone.utc)) < now


def extract(page_html: str, url: str, now: datetime | None = None) -> list[dict]:
    """Job dicts (the shape _to_job builds) for every live JobPosting on the page."""
    now = now or datetime.now(timezone.utc)
    jobs = []
    for block in _LD.findall(page_html or ""):
        try:
            data = json.loads(block.strip().rstrip(";"))
        except ValueError:
            continue
        for p in _walk(data):
            title = _text(p.get("title") or p.get("name"))
            company = _text(p.get("hiringOrganization"))
            if not title or not company or _expired(p.get("validThrough"), now):
                continue
            desc = _text(p.get("description"))[:4000]
            kind = str(p.get("employmentType") or "").upper()
            jobs.append({
                "title": title[:200], "company": company[:200],
                "url": _text(p.get("url")) if str(p.get("url") or "").startswith("http") else url,
                "location": _location(p) or "Not stated",
                "type": "internship" if "INTERN" in kind else "contract" if "CONTRACT" in kind else "fulltime",
                "hr_email": None,
                "description_snippet": desc[:1200], "jd_text": desc,
                "posted_at": str(p.get("datePosted") or "")[:19] or None,
                "required_skills": [],
            })
    return jobs
