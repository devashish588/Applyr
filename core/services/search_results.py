"""Turn web-search results into jobs without AI (PRD phase 2, R6).

A search for a site returns a mix of single job pages and listing pages
("40,091 AI Engineer jobs in India"). Only single job pages become jobs:

1. If the site lets us read the page, take its schema.org JobPosting data.
2. If the site blocks automated reads (Naukri, Indeed, Glassdoor, LinkedIn,
   Dice, Foundit), read title, company and city from the search result's own
   title, whose format each site fixes. Nothing is guessed: a title that does
   not fit the site's pattern is skipped.

The AI extractor stays as the fallback when this finds nothing.
"""
from __future__ import annotations

import re
from urllib.parse import urlparse

from core.services.jobposting_ld import extract

# host fragment -> pattern a single job page's URL path matches
JOB_PAGE = {
    "naukri.com": re.compile(r"/job-listings-"),
    "indeed.": re.compile(r"/(viewjob|rc/clk|pagead/clk)|[?&]jk="),
    "glassdoor.": re.compile(r"/job-listing/"),
    "linkedin.com": re.compile(r"/jobs/view/"),
    "dice.com": re.compile(r"/job-detail/"),
    "foundit.": re.compile(r"/job/"),
    "wellfound.com": re.compile(r"/jobs/\d+"),
    "instahyre.com": re.compile(r"/job-\d+"),
    "cutshort.io": re.compile(r"/job/"),
    "internshala.com": re.compile(r"/(internship|job)/detail/"),
    "arc.dev": re.compile(r"/remote-jobs/[^/]+/[^/]+"),
}
# Sites that block automated reads or disallow them in robots.txt: use the result title only.
NO_FETCH = ("naukri.com", "indeed.", "glassdoor.", "linkedin.com", "dice.com", "foundit.")
_SITE_SUFFIX = re.compile(r"\s*[|\-–—]\s*(naukri(\.com)?|indeed(\.com)?|glassdoor|linkedin( jobs)?|dice(\.com)?|foundit)\s*$", re.I)
_EXPERIENCE = re.compile(r"(\d+\s*(?:-|to)\s*\d+|\d+\+?)\s*years?", re.I)


def is_job_page(url: str) -> bool:
    p = urlparse(url or "")
    host, path = p.netloc.lower(), f"{p.path}?{p.query}"
    return any(h in host and pat.search(path) for h, pat in JOB_PAGE.items())


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", s or "").strip(" -–—|,")


def _slug(s: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (s or "").lower()).strip("-")


def from_title(url: str, title: str) -> dict | None:
    """Title, company, location (and stated experience) from a blocked site's result title.

    Each site's title format is fixed; anything that does not fit it exactly,
    was cut short, or says the position is closed is skipped, never guessed."""
    host = urlparse(url).netloc.lower()
    t = (title or "").strip()
    if "..." in t or "…" in t or "position closed" in t.lower():
        return None
    t = _SITE_SUFFIX.sub("", t)
    role = company = loc = exp = None
    if "naukri.com" in host:
        # "Role - City - Company - 0 to 5 years of experience"; the role itself may contain " - "
        parts = [_clean(x) for x in t.split(" - ")]
        if len(parts) >= 4 and "experience" in parts[-1].lower():
            role, loc, company, exp = " - ".join(parts[:-3]), parts[-3], parts[-2], parts[-1]
            if _slug(company).split("-")[0] not in url.lower():
                return None  # the URL slug names the company: a mismatch means the split was wrong
    elif "linkedin.com" in host:
        m = re.match(r"(?P<co>.+?) hiring (?P<role>.+?) in (?P<loc>.+)$", t) or \
            re.match(r"(?P<role>.+?) at (?P<co>.+?) [—–] (?P<loc>.+)$", t)
        if m:
            role, company, loc = m["role"], m["co"], m["loc"]
    elif "glassdoor." in host:
        m = re.match(r"(?P<co>.+?) hiring (?P<role>.+?) Job in (?P<loc>.+)$", t)
        if m:
            role, company, loc = m["role"], m["co"], m["loc"]
    elif "foundit." in host:
        m = re.match(r"(?P<role>.+?) with (?P<exp>\d.+?Years of Experience) at (?P<co>.+?) in (?P<loc>.+)$", t)
        if m:
            role, company, loc, exp = m["role"], m["co"], m["loc"], m["exp"]
    elif "dice.com" in host:
        # "Role - Company - Location | Dice.com"; the role may contain " - "
        parts = [_clean(x) for x in t.split(" - ")]
        if len(parts) >= 3:
            role, company, loc = " - ".join(parts[:-2]), parts[-2], parts[-1]
    # Indeed titles carry no company name, so an Indeed result alone is not enough.
    if not (role and company):
        return None
    return {"title": _clean(role)[:200], "company": _clean(company)[:200], "location": _clean(loc) or "Not stated",
            "experience": _clean(exp) if exp else None}


def jobs_from_results(results: list[dict], fetch) -> list[dict]:
    """`fetch(url) -> (status, text, error_category)`. Returns job dicts in the _to_job shape."""
    jobs, seen = [], set()
    for r in results or []:
        url = (r.get("url") or "").strip()
        if not url or url in seen or not is_job_page(url):
            continue
        seen.add(url)
        found = []
        if not any(h in urlparse(url).netloc.lower() for h in NO_FETCH):
            _, text, cat = fetch(url)
            found = extract(text, url) if not cat and text else []
        if found:
            jobs.extend(found[:1])  # a job page describes one job
            continue
        if not any(h in urlparse(url).netloc.lower() for h in NO_FETCH):
            continue  # a readable page without JobPosting data: leave it to the AI extractor
        parsed = from_title(url, r.get("title") or "")
        if not parsed:
            continue
        snippet = _clean(r.get("content") or r.get("snippet") or "")[:1200]
        exp_line = f"Experience: {parsed['experience']}. " if parsed["experience"] else ""
        jobs.append({"title": parsed["title"], "company": parsed["company"], "url": url,
                     "location": parsed["location"], "type": "fulltime", "hr_email": None,
                     "description_snippet": (exp_line + snippet)[:1200], "jd_text": exp_line + snippet,
                     "posted_at": None, "required_skills": []})
    return jobs
