"""Hirastra's public job lists: IT jobs and internships for freshers in India.

Hirastra (https://hirastra.com) checks companies' own careers pages three times a
day and links each opening to the employer's own apply page. Its robots.txt allows
these list pages (not /api/), and everything needed is on them, so a run reads at
most four pages and never opens the single job pages. Its pay figures marked
"Est." are its own guesses and are labelled as such.
"""
from __future__ import annotations

import os
import re
from datetime import datetime, timedelta
from typing import Callable, Tuple

from bs4 import BeautifulSoup

HOME = "https://hirastra.com/"
LISTS = ("ai-ml-jobs", "data-analyst-jobs", "developer-jobs")
INTERNSHIPS = "internships"
MAX_JOBS = int(os.getenv("HIRASTRA_MAX_JOBS", "150"))
MAX_AGE_DAYS = int(os.getenv("HIRASTRA_MAX_AGE_DAYS", "30"))
# A company's general careers page names no opening, so the job links to Hirastra's page about it.
_GENERAL_PAGE = re.compile(r"(?i)^https?://[^/]+(/[a-z]{2}(-[a-z]{2})?)?/?(careers?|jobs?|join-us|work-with-us|openings|current-openings|about/careers)?/?$")
_ROW = '<li class="row">'


def _text(node) -> str:
    if node is None:
        return ""
    for hidden in node.select(".sr-only, .tag, [class^=badge]"):
        hidden.decompose()
    return " ".join(node.get_text(" ").split())


def _row(html: str, internship: bool) -> dict | None:
    row = BeautifulSoup(html, "html.parser")
    title, apply = _text(row.select_one(".row__role")), row.select_one("a.btn--apply")
    url = str(apply.get("href") or "") if apply else ""
    company = _text(row.select_one(".row__company"))
    if not title or not company or not url:
        return None
    about = row.select_one(".row__role a")
    page = HOME.rstrip("/") + str(about.get("href") or "") if about else ""
    if url.startswith("/"):
        url = HOME.rstrip("/") + url
    elif page and _GENERAL_PAGE.match(url):
        url = page
    if not url.startswith(("http://", "https://")):
        return None
    place = _text(row.select_one(".row__place")) or "India"
    if "india" not in place.lower():
        place += ", India"
    exp = re.sub(r"\byrs?\b(?: exp\b)?", "years of experience", _text(row.select_one(".row__exp")))
    guess = row.select_one(".row__est") is not None
    pay = _text(row.select_one(".row__pay-value") or row.select_one(".row__pay"))
    skills = [_text(s) for s in row.select(".row__skills li")]
    added = row.select_one("time")
    facts = [f"Experience: {exp}" if exp else "", f"Skills: {', '.join(skills)}" if skills else "",
             f"Pay: {pay}{' (an estimate by Hirastra, not the employer)' if guess else ''}" if pay else ""]
    return {
        "title": title, "company": company, "url": url, "source": "hirastra.com", "location": place,
        "type": "internship" if internship or re.search(r"(?i)\bintern(ship)?\b", title) else "",
        "jd_text": "\n".join(f for f in facts if f),
        "_page": page,
        "posted_at": str(added.get("datetime") or "")[:10] or None if added else None,
    }


def parse_list(html: str, internship: bool = False) -> list[dict]:
    """Every readable row. One at a time: the longest page is 3 MB, too much to parse whole on a small server."""
    return [job for job in (_row(_ROW + part, internship) for part in html.split(_ROW)[1:]) if job]


def fetch_jobs(source, profile: dict | None, http_get: Callable,
               resume_data: dict | None = None) -> Tuple[list[dict], str, str | None, int]:
    """Adapter body. http_get(url) -> (status, text, error_category)."""
    from core.services.relevance import Posting, rank
    prefs = (profile or {}).get("job_preferences") or {}
    pages = LISTS if prefs.get("fulltime_only") else LISTS + (INTERNSHIPS,)
    found, failure = {}, None
    for page in pages:
        status, html, cat = http_get(HOME + page)
        if cat:
            failure = (cat, f"Hirastra {page}: {status} {cat}")
            continue
        for job in parse_list(html, page == INTERNSHIPS):
            page_url = job.pop("_page")
            other = found.get(job["url"])
            if other and page_url and (other["title"], other["company"]) != (job["title"], job["company"]):
                job["url"] = page_url  # one form or careers link shared by several openings
            found.setdefault(job["url"], job)
    if not found:
        cat, why = failure or ("SCHEMA_CHANGED", "Hirastra's lists could not be read")
        return [], cat, why, 0
    oldest = (datetime.now() - timedelta(days=MAX_AGE_DAYS)).date().isoformat()
    recent = [j for j in found.values() if (j["posted_at"] or oldest) >= oldest
              and not (prefs.get("fulltime_only") and j["type"] == "internship")]
    best, _ = rank([Posting(j["title"], j["location"], j["posted_at"] or "", j) for j in recent],
                   profile, resume_data, limit=MAX_JOBS)
    if not best:
        return [], "NO_RESULTS", f"None of {len(recent)} recent openings match your target roles", len(found)
    return [p.raw for p in best], "SUCCESS", None, len(found)
