"""Does a job title match one of the user's target roles?

A role matches when every distinctive word of the role is in the title:
"Data Analyst" needs both "data" and "analyst", so "Data Center Engineer"
no longer passes. Common spellings are folded together first (back-end /
backend, machine learning / ML, SDE / software, science / scientist).

Roles come from both the parsed resume and Settings > Job preferences, so a
role the user adds by hand is searched even when the resume lists others.
"""
from __future__ import annotations

import re
from typing import Iterable, Union

# Words that say nothing about the kind of role.
GENERIC = {
    "engineer", "engineering", "developer", "development", "intern", "internship",
    "senior", "junior", "associate", "staff", "lead", "principal", "i", "ii", "iii", "iv", "1", "2", "3",
    "new", "grad", "graduate", "entry", "level", "the", "and", "of", "for", "a", "an", "in", "to", "with",
    "sr", "jr", "trainee", "fresher", "specialist", "professional", "role", "position", "team", "member",
}

_FOLD = [
    (r"\bmachine[\s-]*learning\b", "ml"),
    (r"\bartificial[\s-]*intelligence\b", "ai"),
    (r"\bdeep[\s-]*learning\b", "dl"),
    (r"\bback[\s-]+end\b", "backend"),
    (r"\bfront[\s-]+end\b", "frontend"),
    (r"\bfull[\s-]*stack\b", "fullstack"),
    (r"\bdev[\s-]*ops\b", "devops"),
    (r"\b(sde|swe)\b", "software"),
    (r"\bmlops\b", "ml ops"),
    (r"\bgen[\s-]*ai\b", "ai generative"),
    (r"\bllms?\b", "llm"),
]
_STEMS = [  # word -> shared stem, so scientist/science and analyst/analytics meet
    (re.compile(r"^scien(ce|tist|tists)$"), "scien"),
    (re.compile(r"^analy(st|sts|tics|tical|sis)$"), "analy"),
    (re.compile(r"^(researcher|research)$"), "research"),
    (re.compile(r"^(data)$"), "data"),
]


def tokens(text: str) -> set[str]:
    t = str(text or "").lower()
    for pat, rep in _FOLD:
        t = re.sub(pat, rep, t)
    out = set()
    for w in re.findall(r"[a-z0-9+#]+", t):
        for pat, stem in _STEMS:
            if pat.match(w):
                w = stem
                break
        out.add(w)
    return out


def role_title(name: str) -> str:
    """"ai engineer" -> "AI Engineer". Names someone already capitalised stay as they are."""
    name = name.strip()
    return re.sub(r"\b(Ai|Ml|Nlp|Llm|Qa|Ui|Ux|Sde|Bi|It)\b", lambda m: m.group(1).upper(), name.title()) if name.islower() else name


def role_names(profile: dict | None, resume_data: dict | None = None) -> list[str]:
    """Roles set in preferences, then the resume's roles, de-duplicated.

    Preferences come first: they are what the user typed, and searches that
    can only take a few roles (JobSpy) use the first ones."""
    roles = list(((profile or {}).get("job_preferences") or {}).get("target_roles") or [])
    roles += list((resume_data or {}).get("roles_json") or (resume_data or {}).get("roles") or [])
    out, seen = [], set()
    for r in roles:
        name = (r.get("role") or r.get("title") or "") if isinstance(r, dict) else str(r)
        name = name.strip()
        if name and name.lower() not in seen:
            seen.add(name.lower())
            out.append(name)
    return out


# Another profession that happens to name the field: "Enterprise Sales Specialist, Document AI" is a sales job.
_OTHER_WORK = re.compile(
    r"(?i)\b(sales|account (?:executive|director|manager)|business development|marketing|gtm|recruit(?:er|ing|ment)|talent acquisition|"
    r"human resources|hr|legal|counsel|paralegal|customer success|product (?:manage\w+|owner)|program manage\w+|"
    r"(?:video|content|copy) ?(?:editor|writer|creator)|copywriter|teacher|tutor|nurse)\b")
_BUILDS = re.compile(r"(?i)\b(engineer\w*|developer|development|programmer|scientist|software|sde|swe)\b")


class RoleMatcher:
    def __init__(self, phrases: Iterable[frozenset[str]]):
        self.phrases = [p for p in dict.fromkeys(phrases) if p]
        self._words = frozenset().union(*self.phrases) if self.phrases else frozenset()

    @classmethod
    def for_user(cls, profile: dict | None, resume_data: dict | None = None) -> "RoleMatcher":
        return cls(frozenset(tokens(name) - GENERIC) for name in role_names(profile, resume_data))

    @classmethod
    def from_keywords(cls, keywords: Iterable[str]) -> "RoleMatcher":
        """Any one keyword is enough (older callers and tests)."""
        return cls(frozenset(tokens(k) - GENERIC) or frozenset([k.lower()]) for k in keywords)

    def __bool__(self) -> bool:
        return bool(self.phrases)

    def matches(self, title: str) -> bool:
        if not self.phrases:
            return True  # no roles known: don't filter
        words = tokens(title)
        other = _OTHER_WORK.search(title or "")
        if other and not _BUILDS.search(title) and not tokens(other.group(0)) & self._words:
            return False
        return any(p <= words for p in self.phrases)


Matchable = Union[RoleMatcher, Iterable[str], None]


def as_matcher(m: Matchable) -> RoleMatcher:
    if isinstance(m, RoleMatcher):
        return m
    return RoleMatcher.from_keywords(list(m or []))
