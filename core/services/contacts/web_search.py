"""Addresses a company has published elsewhere on the public web.

Searches (Tavily, which Applyr already uses for job discovery) for
"@company.com" and keeps addresses on that domain from the result text,
each with the page it came from. LinkedIn is excluded. Used to learn the
company's address format when its own site shows none, the way email
finder tools do. Off without TAVILY_API_KEY.
"""
from __future__ import annotations

import logging
import os
import re

import requests

from core.services.contacts import patterns

logger = logging.getLogger(__name__)
EXCLUDE = ["linkedin.com", "rocketreach.co", "zoominfo.com", "apollo.io", "contactout.com", "signalhire.com",
           "lusha.com", "hunter.io", "snov.io", "skrapp.io", "clearbit.com", "leadiq.com", "seamless.ai"]


def published_addresses(domain: str, company: str = "", *, post=requests.post, limit: int = 8) -> list[dict]:
    """[{email, name_hint, source_url}] for personal-looking addresses on the domain."""
    key = os.getenv("TAVILY_API_KEY", "").strip()
    if not key or not domain:
        return []
    q = f'"@{domain}" {company}'.strip() + " email"
    try:
        r = post("https://api.tavily.com/search", timeout=20, json={
            "api_key": key, "query": q, "max_results": limit, "search_depth": "advanced",
            "include_raw_content": False, "exclude_domains": EXCLUDE})
        if r.status_code != 200:
            return []
        results = r.json().get("results") or []
    except Exception as e:
        logger.info("[contacts] web search unavailable: %s", type(e).__name__)
        return []
    out, seen = [], set()
    for res in results:
        text = f"{res.get('title', '')}\n{res.get('content', '')}"
        for e in patterns.clean_emails(text, domain):
            if e in seen or patterns.is_generic(e):
                continue
            seen.add(e)
            i = text.lower().find(e)
            around = text[max(0, i - 120): i + len(e) + 40]
            names = re.findall(r"[A-Z][a-z'’-]+(?:\s+[A-Z][a-z'’-]+){1,2}", around)
            out.append({"email": e, "names": names, "source_url": res.get("url", "")})
    return out
