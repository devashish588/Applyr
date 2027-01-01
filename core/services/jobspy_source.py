"""Job boards through JobSpy (github.com/speedyapply/JobSpy, MIT).

JobSpy reads LinkedIn, Indeed, Naukri, Glassdoor, Google Jobs and ZipRecruiter
listings without an API key. One Applyr source = one board; the board comes
from the source's host (naukri.com -> naukri). Searches use the user's target
roles and location, newest postings only, capped per run because every new
job gets an AI fit-score call.

These boards' terms of use restrict automated access and they rate-limit
aggressively (LinkedIn most of all), so keep results small and runs spaced
out. JobSpy is optional: without it installed the source reports UNSUPPORTED.

Settings (env):
  JOBSPY_LOCATION   search location; default: profile city, else first
                    non-remote target location
  JOBSPY_COUNTRY    Indeed/Glassdoor country (india, usa, uk, ...); default
                    inferred from the location
  JOBSPY_TERMS      how many of the user's roles to search for (default 5)
  JOBSPY_RESULTS    results per search term, place and board (default 25)
  JOBSPY_HOURS_OLD  only postings newer than this (default 168 = 7 days)
"""
from __future__ import annotations

import math
import os
import re
from datetime import date, datetime
from typing import Callable, Tuple

from core.services.fit_rules import INDIA, india_based
from core.services.github_job_lists import clean_text

# host fragment -> JobSpy site name
SITES = {
    "naukri.com": "naukri",
    "indeed.com": "indeed",
    "linkedin.com": "linkedin",
    "glassdoor": "glassdoor",
    "google.com": "google",
    "ziprecruiter.com": "zip_recruiter",
}
MAX_TERMS = int(os.getenv("JOBSPY_TERMS", "5"))


def site_for(host: str) -> str | None:
    h = (host or "").lower()
    return next((site for frag, site in SITES.items() if frag in h), None)


def search_terms(profile: dict | None, resume_data: dict | None) -> list[str]:
    """The first few of the user's roles (preferences first, then resume)."""
    from core.services.role_match import role_names
    return role_names(profile, resume_data)[:MAX_TERMS] or ["software engineer"]


def _real(value) -> str:
    """Template values from the example profile ("Your City") count as unset."""
    v = str(value or "").strip()
    return "" if re.match(r"(?i)^(your |e\.g\.|example|city$|n/?a$)", v) else v


def search_location(profile: dict | None) -> str:
    if os.getenv("JOBSPY_LOCATION"):
        return os.getenv("JOBSPY_LOCATION", "")
    city = _real(((profile or {}).get("personal") or {}).get("city"))
    if city:
        return city
    from core.services.relevance import preferred_locations
    for loc in preferred_locations(profile):  # skips the example profile's SF/NY
        if loc != "remote":
            return loc.title()
    return ""


def search_places(profile: dict | None, resume_data: dict | None = None) -> list[str]:
    """Near the user first; someone in India also gets the whole country, where most remote jobs are."""
    near = search_location(profile)
    if os.getenv("JOBSPY_LOCATION") or not (INDIA.search(near) or india_based(profile, resume_data)):
        return [near]
    return list(dict.fromkeys([near or "India", "India"]))


def country_for(location: str) -> str:
    return os.getenv("JOBSPY_COUNTRY") or ("india" if INDIA.search(location or "") else "usa")


def _val(v):
    """pandas gives NaN/NaT for missing cells."""
    if v is None:
        return None
    if isinstance(v, float) and math.isnan(v):
        return None
    if str(v) in ("nan", "NaT", "None", ""):
        return None
    return v


def _salary(row: dict) -> str:
    lo, hi, cur, per = (_val(row.get(k)) for k in ("min_amount", "max_amount", "currency", "interval"))
    if lo is None and hi is None:
        return ""
    fmt = lambda x: f"{float(x):,.0f}"
    span = f"{fmt(lo)}-{fmt(hi)}" if lo is not None and hi is not None else fmt(lo if lo is not None else hi)
    return f"{cur or ''} {span}{f' per {per}' if per else ''}".strip()


def to_job(row: dict, site: str, host: str) -> dict | None:
    title = clean_text(_val(row.get("title")) or "")
    url = _val(row.get("job_url_direct")) or _val(row.get("job_url"))
    if not title or not url:
        return None
    desc = str(_val(row.get("description")) or "")
    extra = [p for p in (
        f"Salary: {_salary(row)}" if _salary(row) else "",
        f"Experience: {_val(row.get('experience_range'))}" if _val(row.get("experience_range")) else "",
        f"Skills: {_val(row.get('skills'))}" if _val(row.get("skills")) else "",
    ) if p]
    jd = "\n".join(extra + ([desc] if desc else []))[:4000]
    posted = _val(row.get("date_posted"))
    if isinstance(posted, (date, datetime)):
        posted = posted.isoformat()
    jtype = str(_val(row.get("job_type")) or "").lower()
    location = clean_text(_val(row.get("location")) or "")
    if _val(row.get("is_remote")) is True and "remote" not in location.lower():
        location = f"Remote, {location}".strip(", ")
    return {
        "title": title,
        "company": clean_text(_val(row.get("company")) or ""),
        "url": str(url),
        "source": host,
        "location": location,
        "type": "internship" if "intern" in jtype else "",
        "jd_text": jd,
        "posted_at": str(posted)[:19] if posted else None,
    }


def _scrape(**kw):
    from jobspy import scrape_jobs  # optional dependency
    return scrape_jobs(**kw)


def fetch_jobs(source, profile: dict | None, resume_data: dict | None = None,
               scrape: Callable | None = None) -> Tuple[list[dict], str, str | None, int]:
    host = getattr(source, "host", "") or ""
    site = site_for(host)
    if not site:
        return [], "UNSUPPORTED", f"JobSpy has no board for {host}", 0
    if scrape is None:
        try:
            import jobspy  # noqa: F401
        except ImportError:
            return [], "UNSUPPORTED", "JobSpy is not installed (pip install python-jobspy)", 0
        scrape = _scrape
    places = search_places(profile, resume_data)
    in_india = "India" in places  # a small town's name alone doesn't say which country it is in
    per_term = int(os.getenv("JOBSPY_RESULTS", "25"))
    hours = int(os.getenv("JOBSPY_HOURS_OLD", "168"))
    fulltime_only = bool(((profile or {}).get("job_preferences") or {}).get("fulltime_only"))

    from core.services.role_match import RoleMatcher
    matcher = RoleMatcher.for_user(profile, resume_data)  # boards' own search is loose
    jobs, seen, raw, errors = [], set(), 0, []
    for place, term in [(p, t) for p in places for t in search_terms(profile, resume_data)]:
        if len(errors) >= 2 and not raw:
            break  # the board is refusing us: don't keep asking
        kw = dict(site_name=[site], search_term=term, results_wanted=per_term, hours_old=hours)
        if place:
            kw["location"] = place
        if site in ("indeed", "glassdoor"):
            kw["country_indeed"] = country_for("India" if in_india else place)
        try:
            df = scrape(**kw)
        except Exception as e:  # network, blocking, board changes
            errors.append(str(e)[:200])
            continue
        records = df.to_dict("records") if hasattr(df, "to_dict") else list(df or [])
        raw += len(records)
        for r in records:
            job = to_job(r, site, host)
            if not job or job["url"] in seen or not matcher.matches(job["title"]):
                continue
            if fulltime_only and job["type"] == "internship":
                continue
            seen.add(job["url"])
            jobs.append(job)
    if jobs:
        return jobs, "SUCCESS", None, raw
    if errors:
        msg = errors[0]
        cat = "RATE_LIMITED" if re.search(r"429|rate|too many", msg, re.I) else (
            "BLOCKED" if re.search(r"403|blocked|captcha", msg, re.I) else "NETWORK")
        return [], cat, f"JobSpy {site}: {msg}", raw
    return [], "NO_RESULTS", f"JobSpy {site}: no new postings for {', '.join(search_terms(profile, resume_data))}", raw
