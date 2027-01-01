"""The first visit: add a resume, check what was read from it, start searching.

Everything here comes from the account's own resume and saved profile; what the
person saved always wins over what the resume says.
"""
from __future__ import annotations

from datetime import datetime
from typing import Optional

from core.ai import keys as ai_keys
from core.services import profile_store
from core.services.role_match import role_title

# A skill that names a field more exactly than the parser's general roles do.
_SKILL_ROLES = (
    ("AI Engineer", {"langchain", "langgraph", "llm", "llms", "rag", "generative ai", "genai", "openai", "llamaindex"}),
    ("Machine Learning Engineer", {"machine learning", "pytorch", "tensorflow", "scikit-learn", "deep learning", "keras"}),
)
MAX_ROLES = 5


def suggested_roles(parsed: dict) -> list[str]:
    skills = {str(s).strip().lower() for s in parsed.get("skills") or []}
    roles = [role for role, signs in _SKILL_ROLES if skills & signs]
    for r in parsed.get("roles") or []:
        name = str(r.get("role") if isinstance(r, dict) else r or "").strip()
        name = role_title(name)
        if name and name.lower() not in {x.lower() for x in roles}:
            roles.append(name)
    return roles[:MAX_ROLES]


def _month(value) -> Optional[int]:
    try:
        parts = str(value).split("-")
        return int(parts[0]) * 12 + (int(parts[1]) if len(parts) > 1 else 1)
    except (ValueError, IndexError):
        return None


def suggested_level(parsed: dict, today: Optional[datetime] = None) -> str:
    """entry, mid or senior from the dated jobs on the resume. Internships don't count."""
    now = today or datetime.now()
    this_month, months = now.year * 12 + now.month, 0
    for job in parsed.get("experience") or []:
        if "intern" in str(job.get("title") or job.get("role") or "").lower():
            continue
        start, end = _month(job.get("start_iso")), _month(job.get("end_iso")) or this_month
        if start:
            months += max(0, min(end, this_month) - start)
    return "entry" if months < 24 else "mid" if months < 60 else "senior"


def details(profile: dict, parsed: dict) -> dict:
    """What the details form starts with."""
    me, prefs = profile.get("personal") or {}, profile.get("job_preferences") or {}
    pick = lambda key: str(me.get(key) or parsed.get(key) or "").strip()
    city = str(me.get("city") or str(parsed.get("location") or "").split(",")[0]).strip()
    # Until the details are saved, the profile's name is only what sign-in knew.
    name = pick("name") if prefs.get("target_roles") else str(parsed.get("name") or me.get("name") or "").strip()
    return {
        "name": name, "phone": pick("phone"), "linkedin": pick("linkedin"), "github": pick("github"),
        "portfolio": pick("portfolio"), "city": city,
        "target_roles": prefs.get("target_roles") or suggested_roles(parsed),
        "target_locations": prefs.get("target_locations") or ([city] if city else []),
        "remote_ok": prefs.get("remote_ok", True),
        "fulltime_only": prefs.get("fulltime_only", False),
        "experience_level": prefs.get("experience_level") or suggested_level(parsed),
    }


def status(user_id: Optional[int]) -> dict:
    """step: "resume" (none read yet), "details" (no roles saved yet) or "done"."""
    from core.services.master_resume_service import get_master_resume_service
    resume = get_master_resume_service().get_active(user_id=user_id)
    parsed = (resume or {}).get("parsed_json") or {}
    profile = profile_store.load(user_id)
    has_roles = bool((profile.get("job_preferences") or {}).get("target_roles"))
    count = lambda key: len(parsed.get(key) or [])
    return {
        "step": "resume" if not parsed else "done" if has_roles else "details",
        "resume": {"filename": resume.get("filename"), "skills": count("skills"), "experience": count("experience"),
                   "projects": count("projects"), "education": count("education")} if parsed else None,
        "details": details(profile, parsed),
        "ai_ready": any(ai_keys.get_key(p) for p in ai_keys.PROVIDERS),
    }
