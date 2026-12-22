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
from datetime import datetime, timezone
from urllib.parse import urlparse

HIDE_BELOW = 50

ATS_HOSTS = ("greenhouse.io", "lever.co", "ashbyhq.com", "myworkdayjobs.com", "smartrecruiters.com",
             "workable.com", "recruitee.com", "amazon.jobs", "bamboohr.com", "jobvite.com", "icims.com")
AGGREGATOR_HOSTS = ("indeed.", "linkedin.com", "glassdoor.", "ziprecruiter.", "builtin", "remoteok.",
                    "remoterocketship.", "remotive.", "weworkremotely.", "arc.dev", "dice.com", "wellfound.",
                    "naukri.", "simplyhired.", "monster.", "foundit.")
CHAT_HOSTS = ("t.me", "telegram.", "whatsapp.", "chat.whatsapp")
TEST_HOSTS = ("example.com", "example.org", "localhost")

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

    host = _host(job.get("url"))
    if any(h in host for h in TEST_HOSTS) or (job.get("source") or "") == "test":
        pts -= 60
        why.append("Test data, not a real listing")
    elif any(h in host for h in CHAT_HOSTS):
        pts -= 25
        why.append("Found in a chat channel, not on a company site")
    elif any(h in host for h in ATS_HOSTS):
        why.append("On the company's own job board")
    elif any(h in host for h in AGGREGATOR_HOSTS):
        pts -= 10
        why.append("Copied by a job board, not the company's own page")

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
        why.append(f"Checked open {_days((now - checked).days)}")

    if repost_count >= 2:
        pts -= min(30, 10 * repost_count)
        why.append(f"Posted {repost_count + 1} times by this company")

    if EVERGREEN.search(text):
        pts -= 60
        why.append("Talent-pool or always-open listing")

    return max(0, min(100, pts)), why


def reasons_json(reasons: list[str]) -> str:
    return json.dumps(reasons, ensure_ascii=False)
