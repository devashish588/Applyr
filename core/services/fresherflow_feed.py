"""FresherFlow public feed adapter: verified fresher jobs and internships in India.

FresherFlow (https://fresherflow.in, MIT, github.com/FresherFlow/FresherFlow)
collects fresher openings directly from company career portals and publishes
the live catalog as a free public file (robots.txt allows all). Its own MCP
server reads the same file for anonymous job search.

One request returns the whole catalog (a few hundred rows), so this adapter
filters locally: open, recent, matching the user's target roles, and capped
per run because every new job gets an AI fit-score call.
"""
from __future__ import annotations

import json
import os
from datetime import datetime, timedelta, timezone
from typing import Tuple

from core.services.github_job_lists import role_matcher
from core.services.role_match import as_matcher

FEED_URL = "https://cdn.fresherflow.in/feeds/feed-index.json"
MAX_JOBS = int(os.getenv("FRESHERFLOW_MAX_JOBS", "100"))
MAX_AGE_DAYS = int(os.getenv("FRESHERFLOW_MAX_AGE_DAYS", "30"))

_TYPE_LABELS = {"FULL_TIME": "Full-time", "INTERNSHIP": "Internship", "APPRENTICESHIP": "Apprenticeship",
                "PART_TIME": "Part-time", "CONTRACT": "Contract", "FREELANCE": "Freelance"}


def _parse_ts(value) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None


def job_type_of(row: dict) -> str:
    """internship when it's only an internship/apprenticeship; fresher full-time roles count as new grad."""
    types = set(row.get("employmentTypes") or [])
    if types and types <= {"INTERNSHIP", "APPRENTICESHIP"}:
        return "internship"
    return "newgrad"


def describe(row: dict) -> str:
    """A short plain-text description so the fit scorer has something to read."""
    parts = []
    if row.get("jobFunction"):
        parts.append(f"Function: {row['jobFunction']}")
    types = [_TYPE_LABELS.get(t, t.title()) for t in row.get("employmentTypes") or []]
    if types:
        parts.append(f"Type: {', '.join(types)}")
    if row.get("workMode"):
        parts.append(f"Work mode: {str(row['workMode']).title()}")
    lo, hi = row.get("experienceMin"), row.get("experienceMax")
    if lo is not None or hi is not None:
        parts.append(f"Experience: {lo if lo is not None else 0}-{hi if hi is not None else lo} years")
    else:
        parts.append("Experience: fresher")
    if row.get("salaryRange"):
        parts.append(f"Salary: {row['salaryRange']}")
    if row.get("requiredSkills"):
        parts.append(f"Skills: {', '.join(row['requiredSkills'][:15])}")
    if row.get("allowedCourses"):
        parts.append(f"Eligible courses: {', '.join(row['allowedCourses'][:8])}")
    if row.get("allowedPassoutYears"):
        parts.append(f"Passout years: {', '.join(str(y) for y in row['allowedPassoutYears'])}")
    if row.get("expiresAt"):
        parts.append(f"Apply by: {str(row['expiresAt'])[:10]}")
    return "\n".join(parts)


def select_rows(rows: list[dict], keywords, *, fulltime_only: bool = False,
                max_jobs: int = MAX_JOBS, max_age: int = MAX_AGE_DAYS,
                now: datetime | None = None) -> list[dict]:
    now = now or datetime.now(timezone.utc)
    matcher = as_matcher(keywords)
    oldest = now - timedelta(days=max_age)
    picked = []
    for r in rows:
        if r.get("status") not in (None, "PUBLISHED"):
            continue
        link = r.get("applyLink") or r.get("sourceLink")
        if not link or not r.get("title"):
            continue
        expires = _parse_ts(r.get("expiresAt"))
        if expires and expires < now:
            continue
        posted = _parse_ts(r.get("postedAt") or r.get("publishedAt"))
        if posted and posted < oldest:
            continue
        if fulltime_only and job_type_of(r) == "internship":
            continue
        if not matcher.matches(f"{r.get('title', '')} {r.get('jobFunction') or ''}"):
            continue
        picked.append((posted or oldest, r))
    picked.sort(key=lambda p: p[0], reverse=True)
    return [r for _, r in picked[:max_jobs]]


def to_job(row: dict) -> dict:
    locations = [l for l in (row.get("locations") or []) if l]
    location = ", ".join(locations[:4]) or "India"
    if str(row.get("workMode") or "").upper() == "REMOTE" and "remote" not in location.lower():
        location = f"Remote, {location}"
    if "india" not in location.lower():
        location = f"{location}, India"
    posted = _parse_ts(row.get("postedAt") or row.get("publishedAt"))
    return {
        "title": row["title"].strip(),
        "company": (row.get("company") or "").strip(),
        "url": row.get("applyLink") or row.get("sourceLink"),
        "source": "fresherflow.in",
        "location": location,
        "type": job_type_of(row),
        "jd_text": describe(row),
        "posted_at": posted.astimezone(timezone.utc).replace(tzinfo=None).isoformat(timespec="seconds") if posted else None,
    }


def fetch_jobs(source, profile: dict | None, http_get,
               resume_data: dict | None = None) -> Tuple[list[dict], str, str | None, int]:
    """Adapter body. http_get(url) -> (status, text, error_category)."""
    status, text, cat = http_get(getattr(source, "url", None) or FEED_URL)
    if cat:
        return [], cat, f"FresherFlow feed {status} {cat}", 0
    try:
        rows = json.loads(text).get("opportunities") or []
    except (ValueError, AttributeError):
        return [], "PARSER_ERROR", "FresherFlow feed is not the expected JSON", 0
    if not rows:
        return [], "SCHEMA_CHANGED", "FresherFlow feed has no opportunities", 0
    prefs = (profile or {}).get("job_preferences") or {}
    picked = select_rows(rows, role_matcher(profile, resume_data), fulltime_only=bool(prefs.get("fulltime_only")))
    if not picked:
        return [], "NO_RESULTS", f"No open fresher roles in the last {MAX_AGE_DAYS} days matching your target roles", len(rows)
    return [to_job(r) for r in picked], "SUCCESS", None, len(rows)
