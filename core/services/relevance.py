"""Pick the postings worth scoring from a company board.

A company board (Greenhouse, Lever, Ashby) lists every opening: sales, legal,
senior staff roles in other countries. Each job Applyr keeps costs an AI
fit-score call, so instead of the first N rows we keep the ones that match the
user's roles, prefer their locations and entry-level titles, and take the
newest first.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from typing import Any

from core.services.role_match import RoleMatcher, as_matcher

_SENIOR = re.compile(r"(?i)\b(senior|sr\.?|staff|principal|lead|director|head of|vp|vice president|manager|architect|chief|distinguished)\b")
_JUNIOR = re.compile(r"(?i)\b(intern|internship|new grad|graduate|entry[- ]level|junior|jr\.?|associate|fresher|trainee|apprentice|university|campus|early career)\b|\b(engineer|developer|scientist|analyst) (i|1)\b")
_STAFF = re.compile(r"(?i)\b(staff|principal|director|head of|vp|vice president|chief|distinguished)\b")
_re_staff = _STAFF.search
_TEMPLATE = re.compile(r"(?i)^(your |e\.g\.|example)")
# The example profile.json ships with these; they say nothing about a real user.
_TEMPLATE_LOCATIONS = {"san francisco", "new york"}


@dataclass
class Posting:
    title: str
    location: str = ""
    posted: str = ""          # ISO date/time string, sortable
    raw: Any = field(default=None, repr=False)


def preferred_locations(profile: dict | None) -> list[str]:
    prefs = (profile or {}).get("job_preferences") or {}
    locs = [str(l).strip().lower() for l in prefs.get("target_locations") or [] if l]
    if set(l for l in locs if l != "remote") <= _TEMPLATE_LOCATIONS and len(locs) <= 3:
        locs = [l for l in locs if l == "remote"]
    city = str(((profile or {}).get("personal") or {}).get("city") or "").strip()
    if city and not _TEMPLATE.match(city):
        locs.append(city.lower())
    if prefs.get("remote_ok", True) and "remote" not in locs:
        locs.append("remote")
    return [l for l in locs if l]


def experience_level(profile: dict | None) -> str:
    """entry (default), mid or senior — from Settings > Job preferences."""
    lvl = str(((profile or {}).get("job_preferences") or {}).get("experience_level") or "entry").lower()
    return lvl if lvl in ("entry", "mid", "senior") else "entry"


def score(p: Posting, keywords, locations: list[str], level: str = "entry") -> float | None:
    """None = not a match for the user's roles; higher = better."""
    if not as_matcher(keywords).matches(p.title):
        return None
    s = 1.0
    junior, senior = bool(_JUNIOR.search(p.title)), bool(_SENIOR.search(p.title))
    if level == "entry":
        s += 1.5 if junior else 0
        s -= 3.0 if senior else 0  # outweighs a location match: a senior role near you is still a poor fit
    elif level == "senior":
        s += 1.5 if senior else 0
        s -= 3.0 if junior else 0
    else:
        s -= 1.0 if junior or _re_staff(p.title) else 0
    loc = p.location.lower()
    if locations and any(l in loc for l in locations):
        s += 2.0
    return s


def rank(postings: list[Posting], profile: dict | None, resume_data: dict | None = None,
         limit: int = 25) -> tuple[list[Posting], int]:
    """(best postings, how many matched the user's roles at all)."""
    keywords = RoleMatcher.for_user(profile, resume_data)
    locations = preferred_locations(profile)
    level = experience_level(profile)
    scored = []
    for p in postings:
        s = score(p, keywords, locations, level)
        if s is not None:
            scored.append((s, p.posted or "", p))
    scored.sort(key=lambda t: (t[0], t[1]), reverse=True)
    return [p for _, _, p in scored[:limit]], len(scored)


def prioritise(jobs: list[dict], profile: dict | None, resume_data: dict | None = None) -> list[dict]:
    """Order a run's new jobs best-first (role match, level, location, newest).

    Nothing is dropped: jobs that don't match the user's roles go last, so a
    per-run scoring cap spends AI calls on the likeliest fits first.
    """
    keywords = RoleMatcher.for_user(profile, resume_data)
    locations = preferred_locations(profile)
    level = experience_level(profile)

    def key(job: dict):
        p = Posting(title=str(job.get("title") or ""), location=str(job.get("location") or ""),
                    posted=str(job.get("posted_at") or ""))
        s = score(p, keywords, locations, level)
        return (s is not None, s if s is not None else 0.0, p.posted)

    return sorted(jobs, key=key, reverse=True)
