"""LinkedIn profiles for a company's hiring people, from web search results only.

LinkedIn's own pages are never opened and nothing is sent there: the person opens
the profile and connects themselves. A search result can be out of date, so a
profile is a suggestion to check, and never a reason to work out an email address.
Off without TAVILY_API_KEY.
"""
from __future__ import annotations

import logging
import os
import re
from typing import Optional
from urllib.parse import quote, urlparse

import requests

from core.services.contacts.job_reader import _name_tokens
from core.services.contacts.people import FOUNDER, LEADER, RECRUITER

logger = logging.getLogger(__name__)
MAX_PEOPLE = 3
NOTE_LIMIT = 200  # LinkedIn's limit for a free account's connection note
_PAST = re.compile(r"(?i)\b(ex|former|formerly|previously)\b")


def search_url(name: str, company: str) -> str:
    return "https://www.linkedin.com/search/results/people/?keywords=" + quote(f"{name} {company}".strip())


def profile_url(url: str) -> Optional[str]:
    p = urlparse(url or "")
    host, m = (p.hostname or "").lower(), re.match(r"^/in/([^/?#]+)", p.path)
    return f"https://www.linkedin.com/in/{m.group(1)}/" if m and (host == "linkedin.com" or host.endswith(".linkedin.com")) else None


def _search(query: str, post) -> list[dict]:
    key = os.getenv("TAVILY_API_KEY", "").strip()
    if not key:
        return []
    try:
        r = post("https://api.tavily.com/search", timeout=20, json={
            "api_key": key, "query": query, "max_results": 10, "include_domains": ["linkedin.com"]})
        return (r.json().get("results") or []) if r.status_code == 200 else []
    except Exception as e:
        logger.info("[contacts] LinkedIn lookup unavailable: %s", type(e).__name__)
        return []


def read_results(results: list[dict], company: str) -> list[dict]:
    """[{name, headline, url}] for results whose own title places the person at the company."""
    wanted, out = _name_tokens(company), {}
    for r in results:
        url = profile_url(r.get("url", ""))
        title = re.sub(r"\s*[|\-–]\s*LinkedIn\s*$", "", str(r.get("title") or "")).strip()
        name, _, headline = (x.strip() for x in re.sub(r"\s[–—|]\s", " - ", title).partition(" - "))
        words = set(re.findall(r"[a-z0-9]+", headline.lower()))
        if not url or not headline or not wanted or not all(t in words for t in wanted) or _PAST.search(headline):
            continue
        if 2 <= len(name.split()) <= 5 and not re.search(r"\d", name):
            out.setdefault(url, {"name": name, "headline": headline[:160], "url": url})
    return list(out.values())


def _rank(p: dict) -> int:
    h = p["headline"]
    return 3 if RECRUITER.search(h) else 2 if FOUNDER.search(h) else 1 if LEADER.search(h) else 0


def find(company: str, contact_name: str = "", *, post=requests.post) -> dict:
    """{"contact": profile link of contact_name or None, "people": up to three who hire there}"""
    if not company:
        return {"contact": None, "people": []}
    people = read_results(_search(f"{company} recruiter OR talent acquisition OR HR OR founder", post), company)
    same = lambda p: set(contact_name.lower().split()) <= set(p["name"].lower().split())
    link = None
    if contact_name:
        hit = next((p for p in people if same(p)), None) or \
            next((p for p in read_results(_search(f"{contact_name} {company}", post), company) if same(p)), None)
        link = hit["url"] if hit else None
    hiring = sorted((p for p in people if _rank(p) and p["url"] != link), key=_rank, reverse=True)
    return {"contact": link, "people": hiring[:MAX_PEOPLE]}


def note(sender: str, name: str, title: str, company: str) -> str:
    """A short connection note the person can paste. Never longer than LinkedIn allows."""
    first = name.split()[0] if name else ""
    hello, me = f"Hello {first}," if first else "Hello,", f" I'm {sender}." if sender else ""
    title = re.sub(r"\s*[(\[|–-].*$", "", title).strip() or title
    ask = f" I'm applying for {title} at {company}." if title else f" I'm interested in {company}."
    for end in (" Good teams grow by backing new talent. I would value any guidance. Thank you.",
                " I would value any guidance. Thank you.", ""):
        text = hello + me + ask + end
        if len(text) <= NOTE_LIMIT:
            return text
    return text[:NOTE_LIMIT - 1].rstrip() + "…"


def add_to(result: dict, sender: str, *, lookup=find) -> dict:
    """Put profile links and ready notes on a finder result."""
    job = result.get("job") or {}
    company, title = job.get("company") or "", job.get("title") or ""
    contact = result.get("contact") or {}
    found = lookup(company, contact.get("name") or "")
    for c in ([contact] if contact else []) + list(result.get("alternates") or []):
        known = found["contact"] if c is contact else None
        c["linkedin"] = {"url": known or search_url(c["name"], company), "is_profile": bool(known),
                         "note": note(sender, c["name"], title, company)}
    result["linkedin_people"] = [{**p, "note": note(sender, p["name"], title, company)} for p in found["people"]]
    return result
