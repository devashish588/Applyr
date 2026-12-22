"""Company address formats: build candidates from a name, learn the format
from addresses the company publishes."""
from __future__ import annotations

import re
import unicodedata
from collections import Counter
from typing import Iterable, Optional

EMAIL_RE = re.compile(r"(?<![\w.+-])([A-Za-z0-9._%+-]{1,64}@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,24})(?![\w-])")

# Shared inboxes. A published one is a fair fallback (PRD F6); it is never
# taken for a person.
ROLE_INBOXES = {
    "careers", "career", "jobs", "job", "hr", "hiring", "talent", "recruiting", "recruitment",
    "recruiter", "people", "join", "joinus", "work", "apply", "resume", "resumes", "cv",
}
GENERIC_INBOXES = ROLE_INBOXES | {
    "info", "hello", "hi", "contact", "support", "help", "sales", "press", "media", "pr",
    "admin", "office", "team", "billing", "legal", "privacy", "security", "abuse", "noreply",
    "no-reply", "donotreply", "marketing", "partners", "partnerships", "investors", "ir",
    "webmaster", "postmaster", "feedback", "service", "enquiries", "enquiry", "inquiries", "dpo",
    "grievance", "compliance", "accounts", "finance", "ops", "operations", "community",
}
_ASSET_EXT = (".png", ".jpg", ".jpeg", ".gif", ".svg", ".webp", ".css", ".js")

# Format name -> builder(first, last). Order = how common they are in practice.
FORMATS = {
    "first.last": lambda f, l: f"{f}.{l}",
    "first": lambda f, l: f,
    "flast": lambda f, l: f"{f[0]}{l}",
    "firstlast": lambda f, l: f"{f}{l}",
    "first_last": lambda f, l: f"{f}_{l}",
    "f.last": lambda f, l: f"{f[0]}.{l}",
    "firstl": lambda f, l: f"{f}{l[0]}",
    "last.first": lambda f, l: f"{l}.{f}",
    "last": lambda f, l: l,
    "first-last": lambda f, l: f"{f}-{l}",
    "lastf": lambda f, l: f"{l}{f[0]}",
}


def ascii_word(s: str) -> str:
    s = unicodedata.normalize("NFKD", s or "").encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z]", "", s.lower())


_SUFFIX = {"jr", "sr", "ii", "iii", "iv", "phd", "md", "mba", "dr", "mr", "mrs", "ms", "prof"}


def split_name(full: str) -> Optional[tuple[str, str]]:
    """('jane', 'doe') from 'Dr. Jane van Doe Jr.'; None when there is no first and last name."""
    words = [ascii_word(w) for w in re.split(r"[\s,]+", full or "")]
    words = [w for w in words if w and w not in _SUFFIX]
    if len(words) < 2:
        return None
    return words[0], words[-1]


def candidates(full_name: str, domain: str, prefer: Optional[str] = None) -> list[tuple[str, str]]:
    """[(format, address)], the learned format first."""
    parts = split_name(full_name)
    if not parts:
        return []
    f, l = parts
    order = ([prefer] if prefer in FORMATS else []) + [k for k in FORMATS if k != prefer]
    seen, out = set(), []
    for k in order:
        local = FORMATS[k](f, l)
        if local and local not in seen:
            seen.add(local)
            out.append((k, f"{local}@{domain}"))
    return out


def clean_emails(text: str, domain: Optional[str] = None) -> list[str]:
    """Addresses in text (optionally on one domain or its subdomains), lowercased, de-duplicated."""
    out, seen = [], set()
    for m in EMAIL_RE.findall(text or ""):
        e = m.lower().strip(".")
        if e.endswith(_ASSET_EXT) or e in seen:
            continue
        if domain and not on_domain(e, domain):
            continue
        seen.add(e)
        out.append(e)
    return out


def on_domain(email: str, domain: str) -> bool:
    host = email.rsplit("@", 1)[-1].lower()
    domain = domain.lower()
    return host == domain or host.endswith("." + domain)


def is_generic(email: str) -> bool:
    local = email.split("@", 1)[0].lower()
    return local in GENERIC_INBOXES or re.sub(r"[\d._-]+$", "", local) in GENERIC_INBOXES


def is_role_inbox(email: str) -> bool:
    local = email.split("@", 1)[0].lower()
    return local in ROLE_INBOXES


def format_of(email: str, full_name: str) -> Optional[str]:
    """Which FORMATS entry produced this address for this person, if any."""
    parts = split_name(full_name)
    if not parts:
        return None
    local = email.split("@", 1)[0].lower()
    for k, build in FORMATS.items():
        if build(*parts) == local:
            return k
    return None


def learn_format(known: Iterable[tuple[str, str]]) -> Optional[tuple[str, int]]:
    """(format, how many examples) from (email, full name) pairs seen on public pages."""
    votes = Counter(f for f in (format_of(e, n) for e, n in known) if f)
    if not votes:
        return None
    fmt, n = votes.most_common(1)[0]
    return fmt, n


def guess_format_from_locals(emails: Iterable[str]) -> Optional[str]:
    """Weak hint from personal-looking addresses with no names attached: 'a.b' looks like first.last."""
    locs = [e.split("@", 1)[0] for e in emails if not is_generic(e)]
    if not locs:
        return None
    dotted = sum(1 for x in locs if re.fullmatch(r"[a-z]+\.[a-z]+", x))
    single = sum(1 for x in locs if re.fullmatch(r"[a-z]{3,12}", x))
    if dotted and dotted >= single:
        return "first.last"
    if single:
        return "first"
    return None
