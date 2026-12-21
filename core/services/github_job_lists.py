"""Community-maintained GitHub job lists (SimplifyJobs, speedyapply, vanshb03).

These README tables list internship and new-grad openings with direct company
application links and are refreshed many times a day. One table row = one job:
company, role, location, apply link, age.

Parsing is adapted from SearchTern's scraper (backend/scraper.py):
    Copyright (c) 2026 KSaifStack — MIT License
    https://github.com/KSaifStack/SearchTern

The lists themselves carry no license; they are public link directories meant
for job seekers. Applyr only reads them to find openings for its own user.
"""
from __future__ import annotations

import os
import re
import unicodedata
from datetime import datetime, timedelta
from typing import Tuple

from bs4 import BeautifulSoup

# url -> (display name, job type). Job type is what the list is *about*; a role
# on the new-grad list is tagged newgrad even when its title doesn't say so.
GITHUB_LISTS = {
    "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/README.md":
        ("SimplifyJobs — New Grad 2027", "newgrad"),
    "https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/dev/README.md":
        ("SimplifyJobs — Summer 2027 Internships", "internship"),
    "https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/dev/README-Off-Season.md":
        ("SimplifyJobs — Off-Season Internships", "internship"),
    "https://raw.githubusercontent.com/speedyapply/2027-SWE-College-Jobs/main/NEW_GRAD_USA.md":
        ("speedyapply — 2027 SWE New Grad", "newgrad"),
    "https://raw.githubusercontent.com/speedyapply/2027-SWE-College-Jobs/main/README.md":
        ("speedyapply — 2027 SWE Internships", "internship"),
    "https://raw.githubusercontent.com/vanshb03/Summer2027-Internships/dev/README.md":
        ("vanshb03 — Summer 2027 Internships", "internship"),
    "https://raw.githubusercontent.com/vanshb03/Summer2027-Internships/dev/OFFSEASON_README.md":
        ("vanshb03 — Off-Season Internships", "internship"),
    # AI / ML / data roles (same table format as the SWE lists, plus salary).
    "https://raw.githubusercontent.com/speedyapply/2027-AI-College-Jobs/main/NEW_GRAD_USA.md":
        ("speedyapply — 2027 AI New Grad (USA)", "newgrad"),
    "https://raw.githubusercontent.com/speedyapply/2027-AI-College-Jobs/main/NEW_GRAD_INTL.md":
        ("speedyapply — 2027 AI New Grad (International)", "newgrad"),
    "https://raw.githubusercontent.com/speedyapply/2027-AI-College-Jobs/main/README.md":
        ("speedyapply — 2027 AI Internships (USA)", "internship"),
    "https://raw.githubusercontent.com/speedyapply/2027-AI-College-Jobs/main/INTERN_INTL.md":
        ("speedyapply — 2027 AI Internships (International)", "internship"),
}

# Each list has thousands of rows and every new job gets an AI fit-score call,
# so only the freshest, most relevant rows are taken per run. Dedup means later
# runs only score postings Applyr hasn't seen.
MAX_JOBS = int(os.getenv("GITHUB_LIST_MAX_JOBS", "40"))
MAX_AGE_DAYS = int(os.getenv("GITHUB_LIST_MAX_AGE_DAYS", "14"))

# Words too generic to say what a role is about ("AI Engineer" -> "ai").
_GENERIC = {
    "engineer", "engineering", "developer", "development", "intern", "internship",
    "senior", "junior", "associate", "staff", "lead", "principal", "i", "ii", "iii",
    "new", "grad", "graduate", "entry", "level", "the", "and", "of", "for", "a",
}


# ── Text cleanup (from SearchTern) ────────────────────────────────────────────
def clean_text(text) -> str:
    text = str(text or "").replace("\u21b3", "")
    text = re.sub(r"\*+|`+|~+", "", text)
    # Drop emoji and symbols (🔒, 🇺🇸, 🛂) but keep accented letters (Zürich, São Paulo).
    text = "".join(ch for ch in text if ch < "\x80" or unicodedata.category(ch)[0] in "LMNPZ")
    return re.sub(r"\s+", " ", text).strip()


_UUID_RE = re.compile(r"(?i)(?<![0-9a-f])[0-9a-f]{8}(?:[-\s]?[0-9a-f]{4}){3}[-\s]?[0-9a-f]{12}(?![0-9a-f])")
_HEX_ID_RE = re.compile(r"(?i)[0-9a-f]{4,12}")
_LONG_ID_RE = re.compile(r"\b\d{6,}\b")


def clean_company(company) -> str:
    """Drop scraper IDs that leak into company names."""
    name = _UUID_RE.sub(" ", clean_text(company))
    tokens = name.split()
    start = len(tokens)
    while start > 0 and _HEX_ID_RE.fullmatch(tokens[start - 1]):
        start -= 1
    tail = tokens[start:]
    if len(tail) >= 2 and any(len(t) >= 8 for t in tail):
        name = " ".join(tokens[:start])
    name = _LONG_ID_RE.sub(" ", name)
    return re.sub(r"\s+", " ", name).strip(" -|")


_MONTHS = {m: i for i, m in enumerate(
    ["jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec"], 1)}


def days_ago(date, today: datetime | None = None) -> int | None:
    """'0d', '2w', '3mo', 'Dec 20', '2026-12-01' -> days ago; None if unreadable."""
    today = today or datetime.now()
    s = str(date or "").strip(" '\"").strip()
    if not s:
        return None
    if s.isdigit():
        return int(s)
    if re.match(r"^\d{4}-\d{2}-\d{2}", s):
        try:
            return max(0, (today - datetime.fromisoformat(s[:10])).days)
        except ValueError:
            return None
    m = re.fullmatch(r"(\d+)\s*([a-z]+)", s.lower())
    if m:
        n, unit = int(m.group(1)), m.group(2)
        if unit.startswith("h"):
            return 0
        if unit.startswith("d"):
            return n
        if unit.startswith("w"):
            return n * 7
        if unit.startswith("m"):
            return n * 30
        return None
    m = re.fullmatch(r"([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2})", s)
    if m and m.group(1).lower() in _MONTHS:
        try:
            dt = datetime(today.year, _MONTHS[m.group(1).lower()], int(m.group(2)))
        except ValueError:
            return None
        if (dt - today).days > 7:  # e.g. "Dec 30" read in January
            dt = dt.replace(year=today.year - 1)
        return max(0, (today - dt).days)
    return None


# ── Table parsers (from SearchTern) ───────────────────────────────────────────
def parse_html_tables(text: str) -> list[dict]:
    """SimplifyJobs READMEs: HTML <table>s, columns Company|Role|Location|Apply|Age."""
    rows, last_company = [], ""
    for table in BeautifulSoup(text, "html.parser").find_all("table"):
        for tr in table.find_all("tr"):
            cells = tr.find_all("td")
            if len(cells) < 4:
                continue
            raw = clean_text(cells[0].get_text(strip=True))
            company = clean_company(raw) if raw else last_company
            if raw and company:
                last_company = company
            link = cells[-2].find("a")
            if not company or not link or not link.get("href"):
                continue  # closed listings have no apply link
            rows.append({
                "company": company,
                "role": clean_text(cells[1].get_text(strip=True)),
                "location": clean_text(cells[2].get_text(separator=", ", strip=True)),
                "link": link["href"],
                "date": clean_text(cells[-1].get_text(strip=True)),
            })
    return rows


def parse_markdown_tables(text: str) -> list[dict]:
    """vanshb03 / speedyapply READMEs: Markdown pipe tables with HTML in cells."""
    rows, last_company = [], ""
    for line in text.splitlines():
        s = line.strip()
        if not s.startswith("|") or re.match(r"^\|\s*[-:]+\s*\|", s) or re.match(r"^\|\s*Company\s*\|", s, re.I):
            continue
        cells = [c.strip() for c in s.split("|")[1:-1]]
        if len(cells) < 5:
            continue
        raw = clean_text(re.sub(r"<[^>]+>", "", cells[0]))
        raw = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", raw)  # [Company](url) -> Company
        company = clean_company(raw) if raw else last_company
        if raw and company:
            last_company = company
        role = clean_text(re.sub(r"<[^>]+>", "", cells[1]))
        loc = re.sub(r"(?i)</?\s*br\s*/?>", ", ", cells[2])
        loc = re.sub(r"(?is)<summary>.*?</summary>", "", loc)
        loc = clean_text(re.sub(r"<[^>]+>", "", loc))
        loc = re.sub(r"\s*,\s*(,\s*)+", ", ", loc).strip(" ,")
        link = ""
        for cell in reversed(cells):
            m = re.search(r'href="([^"]+)"', cell)
            if m:
                link = m.group(1)
                break
        if not company or not role or not link:
            continue
        rows.append({"company": company, "role": role, "location": loc, "link": link,
                     "date": clean_text(re.sub(r"<[^>]+>", "", cells[-1]))})
    return rows


def parse_list(text: str) -> list[dict]:
    return parse_html_tables(text) if "<table" in text.lower() else parse_markdown_tables(text)


# ── Selection ─────────────────────────────────────────────────────────────────
def role_keywords(profile: dict | None, resume_data: dict | None = None) -> list[str]:
    """Distinctive words across the user's roles (resume + preferences). Informational;
    matching uses role_matcher(), which needs every word of one role."""
    from core.services.role_match import GENERIC, role_names, tokens
    words = set()
    for name in role_names(profile, resume_data):
        words |= tokens(name) - GENERIC
    return sorted(words)


def role_matcher(profile: dict | None, resume_data: dict | None = None):
    from core.services.role_match import RoleMatcher
    return RoleMatcher.for_user(profile, resume_data)


def select_rows(rows: list[dict], keywords, max_jobs: int = MAX_JOBS,
                max_age: int = MAX_AGE_DAYS, today: datetime | None = None) -> list[dict]:
    """Freshest rows within max_age whose title matches one of the user's roles.

    keywords: a RoleMatcher, or plain keywords (any one matches)."""
    from core.services.role_match import as_matcher
    matcher = as_matcher(keywords)
    picked = []
    for r in rows:
        age = days_ago(r["date"], today)
        if age is None or age > max_age:
            continue
        if not matcher.matches(r["role"]):
            continue
        picked.append((age, r))
    picked.sort(key=lambda p: p[0])
    out = []
    for age, r in picked[:max_jobs]:
        out.append({**r, "age_days": age})
    return out


def to_job(row: dict, job_type: str, list_name: str, host: str, today: datetime | None = None) -> dict:
    today = today or datetime.now()
    posted = (today - timedelta(days=row["age_days"])).replace(microsecond=0).isoformat()
    return {
        "title": row["role"][:200],
        "company": row["company"][:200],
        "url": row["link"],
        "source": host,
        "location": row["location"] or "Unspecified",
        "type": job_type,
        "posted_at": posted,
        "hr_email": None,
        "description_snippet": "",
        "jd_text": "",
        "required_skills": [],
        "_list_name": list_name,
    }


def fetch_jobs(source, profile: dict | None, http_get,
               resume_data: dict | None = None) -> Tuple[list[dict], str, str | None, int]:
    """Adapter body. http_get(url) -> (status, text, error_category)."""
    name, job_type = GITHUB_LISTS.get(source.url, (getattr(source, "name", "") or "GitHub list", ""))
    if not job_type:
        low = source.url.lower()
        job_type = "newgrad" if "grad" in low else "internship"
    if job_type == "internship" and ((profile or {}).get("job_preferences") or {}).get("fulltime_only"):
        return [], "FILTERED", "Skipped: profile is set to full-time roles only (fulltime_only)", 0
    status, text, cat = http_get(source.url)
    if cat:
        return [], cat, f"GitHub list {status} {cat}" if status else cat, 0
    try:
        rows = parse_list(text or "")
    except Exception as e:
        return [], "PARSER_ERROR", str(e)[:500], 0
    if not rows:
        return [], "SCHEMA_CHANGED", "No table rows found in list", 0
    picked = select_rows(rows, role_matcher(profile, resume_data))
    jobs = [to_job(r, job_type, name, source.host) for r in picked]
    if not jobs:
        return [], "NO_RESULTS", f"No open roles in the last {MAX_AGE_DAYS} days matching your target roles", len(rows)
    return jobs, "SUCCESS", None, len(rows)
