"""Real-job score (PRD phase 1, R3): how likely a listing is a real, open job.

Deterministic, no AI. Starts at 100 and subtracts for each warning sign; the
reasons are plain sentences shown on the job card. Jobs under HIDE_BELOW, and
closed jobs, are hidden from Discover unless the user asks to see them.

Signals (proxies, tuned from the PRD's ghost-job section):
- posting date known, and its age (first-seen date when the source gives none)
- still on the company's board (liveness check), or gone
- reposted with a new ID several times
- evergreen / talent-pool wording
- asks the candidate for money
- where it came from: the company's own ATS board, an aggregator copy, a chat channel, test data
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone
from urllib.parse import urlparse

HIDE_BELOW = 50

ATS_HOSTS = ("greenhouse.io", "lever.co", "ashbyhq.com", "myworkdayjobs.com", "smartrecruiters.com",
             "workable.com", "recruitee.com", "amazon.jobs", "bamboohr.com", "jobvite.com", "icims.com")
AGGREGATOR_HOSTS = ("indeed.", "linkedin.com", "glassdoor.", "ziprecruiter.", "builtin", "remoteok.",
                    "remoterocketship.", "remotive.", "weworkremotely.", "arc.dev", "dice.com", "wellfound.",
                    "naukri.", "simplyhired.", "monster.", "foundit.")
CHAT_HOSTS = ("t.me", "telegram.", "whatsapp.", "chat.whatsapp")
TEST_HOSTS = ("example.com", "example.org", "localhost")
SOCIAL_HOSTS = ("facebook.com", "instagram.com", "twitter.com", "x.com", "reddit.com", "threads.net")
PASTED = ("walk_in", "hiring_post")
UNCONFIRMED_HOURS = 24  # PRD gate: a shown job is confirmed open within the last 24 hours

EVERGREEN = re.compile(
    r"\b(talent (pool|community|network)|future (opportunit|opening|role)|general application|"
    r"always hiring|expression of interest|evergreen|pipeline role|open application|speculative application)\b", re.I)
ASKS_MONEY = re.compile(
    r"\b(registration|training|security|processing|document(ation)?|placement|joining) (fee|charges?|deposit)\b|"
    r"\bpay(ment)? (after|before) (placement|joining)\b|\brefundable (fee|deposit)\b", re.I)


def _dt(value) -> datetime | None:
    if not value:
        return None
    try:
        d = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
    except ValueError:
        try:
            d = datetime.strptime(str(value)[:10], "%Y-%m-%d")
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def _host(url: str | None) -> str:
    try:
        return urlparse(url or "").netloc.lower()
    except ValueError:
        return ""


def _days(n: int) -> str:
    return "today" if n <= 0 else "1 day ago" if n == 1 else f"{n} days ago"


def score(job: dict, repost_count: int = 0, now: datetime | None = None) -> tuple[int, list[str]]:
    """Return (0-100 score, reasons). `repost_count` = other listings of the same role at the same company."""
    now = now or datetime.now(timezone.utc)
    pts, why = 100, []
    if job.get("closed_at"):
        return 0, ["No longer on the company's job board"]

    text = f"{job.get('title') or ''}\n{job.get('jd_text') or ''}"
    if ASKS_MONEY.search(text):
        return 5, ["Asks the candidate to pay a fee"]

    from core.services.job_listing_gate import is_search_page
    if is_search_page(job.get("url")):
        return 0, ["A search or listing page, not one job"]
    walk_in = None
    if (job.get("source") or "") == "walk_in":  # PRD R10: a walk-in lasts until its last date
        from core.services.hiring_posts import walk_in_end
        walk_in = walk_in_end(job.get("jd_text") or "", now.date())
        if walk_in and walk_in < now.date():
            return 0, ["The walk-in date has passed"]

    host = _host(job.get("url"))
    social = any(host == h or host.endswith("." + h) for h in SOCIAL_HOSTS) or "linkedin.com/posts/" in (job.get("url") or "")
    if any(h in host for h in TEST_HOSTS) or (job.get("source") or "") == "test":
        pts -= 60
        why.append("Test data, not a real listing")
    elif any(h in host for h in CHAT_HOSTS):
        pts -= 25
        why.append("Found in a chat channel, not on a company site")
    elif social:
        pts -= 25
        why.append("A social media post, not a company job page")
    elif any(h in host for h in ATS_HOSTS):
        why.append("On the company's own job board")
    elif any(h in host for h in AGGREGATOR_HOSTS):
        pts -= 10
        why.append("Copied by a job board, not the company's own page")

    if (job.get("source") or "") in PASTED:  # nobody but the person who pasted it vouches for it
        from core.services.hiring_posts import company_domains, own_site, read_post
        post, url = read_post(job.get("jd_text") or ""), job.get("url") or ""
        sites = company_domains(post, url if url.startswith("http") else None)
        pts -= 25 if own_site(job.get("company") or "", sites) else 45
        why.append("From a post you pasted")
        if sites and not own_site(job.get("company") or "", sites):
            why.append(f"{sites[0]} doesn't look like the company's own site")
    if walk_in:
        why.append(f"Walk-in until {walk_in.strftime('%d %b %Y')}")
    posted = _dt(job.get("posted_at"))
    seen = _dt(job.get("scraped_at"))
    if posted:
        age = (now - posted).days
        why.append(f"Posted {_days(age)}")
    elif seen:
        age = (now - seen).days
        pts -= 15
        why.append(f"Posting date unknown; first seen {_days(age)}")
    else:
        age = None
        pts -= 25
        why.append("Posting date unknown")
    if age is not None:
        if age > 45:
            pts -= 55  # the PRD drops listings after 45 days
            why.append("Older than 45 days")
        elif age > 30:
            pts -= 30 if posted else 40  # first-seen age is only a lower bound on the real age
            why.append("Older than 30 days")
        elif age > 14:
            pts -= 5

    checked = _dt(job.get("last_checked_at"))
    if checked and (now - checked).days <= 2:
        why.append(f"Checked open on {checked.strftime('%d %b')}")  # a date: this text is saved and read later
    # PRD phase 4: a listed job must be confirmed open, by the daily check or by its
    # source listing it again. One nobody could confirm in 24 hours is hidden.
    relisted = _dt(job.get("last_seen_at"))
    confirmed = max((d for d in (checked, relisted) if d), default=None)
    limit = timedelta(hours=UNCONFIRMED_HOURS)
    if (str(job.get("url") or "").startswith("http") and seen and now - seen >= limit
            and (confirmed is None or now - confirmed >= limit)):
        pts = min(pts, HIDE_BELOW - 10)
        why.append("Not confirmed open in the last 24 hours")

    if repost_count >= 2:
        pts -= min(30, 10 * repost_count)
        why.append(f"Posted {repost_count + 1} times by this company")

    if EVERGREEN.search(text):
        pts -= 60
        why.append("Talent-pool or always-open listing")

    return max(0, min(100, pts)), why


def reasons_json(reasons: list[str]) -> str:
    return json.dumps(reasons, ensure_ascii=False)
