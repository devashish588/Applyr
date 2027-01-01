"""Today's shortlist (PRD phase 3, R9): 10 to 20 jobs a day, each with why it fits.

Takes the feed as /api/jobs/prioritized ranks it (real, open jobs that passed
the fit rules, best first), drops jobs the user already has an application
for, and writes a few plain lines per job from the stored match analysis: the
skills it matches, the skills it asks for that the resume lacks, the years it
asks, where it is, and how fresh it is. No AI call is made.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone

DEFAULT_SIZE = 15
MAX_SIZE = 20
NEW_HOURS = 36


def _when(value) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        dt = value
    else:
        try:
            dt = datetime.fromisoformat(str(value).replace("Z", "+00:00")[:32])
        except ValueError:
            return None
    # Applyr stores naive local times (scraped_at); read them as this machine's local time.
    return dt if dt.tzinfo else dt.astimezone()


def _ago(dt: datetime, now: datetime) -> str:
    days = (now - dt).days
    if days <= 0:
        return "today"
    return "yesterday" if days == 1 else f"{days} days ago"


def _skills(reqs) -> list[str]:
    return [r.split(":", 1)[1].strip() for r in reqs or [] if isinstance(r, str) and r.lower().startswith("skill:")]


def skills_in_text(skills, text: str) -> list[str]:
    """Resume skills the job text actually names (whole words; 1-letter skills like R only in capitals)."""
    out = []
    for sk in skills or []:
        sk = str(sk).strip()
        if not sk or not text:
            continue
        if len(sk) == 1:
            pat = re.compile(r"(?<![A-Za-z0-9&/])" + re.escape(sk) + r"(?![A-Za-z0-9&+#/])")
        else:
            pat = re.compile(r"(?<![\w+#])" + re.escape(sk) + r"(?![\w+#])", re.I)
        if pat.search(text) and sk not in out:
            out.append(sk)
    return out


def why_it_fits(job: dict, baseline: dict | None, now: datetime, resume_skills=None) -> list[str]:
    """Short reasons, most useful first. Matched skills come from the job's own text, so a
    job that names none of your skills says nothing about skills rather than guessing."""
    b = baseline if isinstance(baseline, dict) else {}
    lines = []
    text = " ".join(str(job.get(k) or "") for k in ("title", "jd_text"))
    matched = skills_in_text(resume_skills, text) if resume_skills is not None else _skills(b.get("matched_requirements"))
    if matched:
        lines.append("Matches your skills: " + ", ".join(matched[:5]))
    missing = _skills(b.get("missing_requirements"))
    if missing:
        lines.append("Asks for what your resume lacks: " + ", ".join(missing[:4]))
    years = job.get("exp_min_years")
    if years in (None, ""):
        m = re.search(r"(\d{1,2})\s*\+?\s*(?:-|to)?\s*\d{0,2}\s*years?", job.get("jd_text") or "", re.I)
        years = int(m.group(1)) if m and int(m.group(1)) <= 15 else None
    lines.append("No years of experience asked" if years in (None, "", 0)
                 else f"Asks for {float(years):g}+ year{'s' if float(years) != 1 else ''}")
    loc = (job.get("location") or "").strip()
    if loc:
        lines.append(f"Where: {loc}")
    posted = _when(job.get("posted_at"))
    if posted:
        lines.append(f"Posted {_ago(posted, now)}")
    else:
        seen = _when(job.get("scraped_at"))
        lines.append(f"First seen {_ago(seen, now)}, posting date unknown" if seen else "Posting date unknown")
    return lines


_FRESHNESS = {"HOT": 0, "WARM": 3, "COLD": 10, "REVIEW": 15}  # points an older or unclear posting loses against a fresh one
FITS = 50


def shown_score(job: dict, baseline: dict | None) -> float | None:
    """The one fit score every page shows: what the run gave the job, else the rule-based one."""
    score = job.get("fit_score")
    return score if score is not None else (baseline or {}).get("final_score")


def best_first(ranked: list[dict]) -> list[dict]:
    """The best fits first, newer ones ahead of equals. Jobs scored under 50 are left out while better ones exist."""
    scored = [(shown_score(i.get("job") or {}, i.get("baseline_analysis")), i) for i in ranked]
    good = [(s, i) for s, i in scored if s is None or s >= FITS] or scored
    worth = lambda s, i: (s if s is not None else FITS) - _FRESHNESS.get((i.get("priority") or {}).get("tier"), 0)
    return [i for _, i in sorted(good, key=lambda x: -worth(*x))]  # a stable sort: the feed's own order breaks ties


def build_shortlist(ranked: list[dict], applied_job_ids: set, now: datetime | None = None,
                    size: int = DEFAULT_SIZE, resume_skills=None) -> dict:
    """Pick today's jobs from the ranked feed (items shaped like /api/jobs/prioritized)."""
    now = now or datetime.now(timezone.utc)
    size = max(1, min(int(size or DEFAULT_SIZE), MAX_SIZE))
    ranked = best_first(ranked)
    picked, new_count = [], 0
    for item in ranked:
        job = item.get("job") or {}
        if job.get("id") in applied_job_ids:
            continue
        seen = _when(job.get("scraped_at"))
        is_new = bool(seen and (now - seen).total_seconds() < NEW_HOURS * 3600)
        new_count += is_new
        if len(picked) < size:
            base = item.get("baseline_analysis") or {}
            reasons = job.get("real_reasons")
            if isinstance(reasons, str):
                try:
                    reasons = json.loads(reasons)
                except ValueError:
                    reasons = [reasons]
            picked.append({
                "job": {k: job.get(k) for k in ("id", "title", "company", "location", "url", "posted_at",
                                                "scraped_at", "real_score", "source")},
                "fit_score": shown_score(job, base),
                "real_reasons": reasons or [],
                "priority": item.get("priority"),
                "is_new": is_new,
                "why": why_it_fits(job, base, now, resume_skills),
            })
    return {"shortlist": picked, "eligible": sum(1 for i in ranked if (i.get("job") or {}).get("id") not in applied_job_ids),
            "new_today": new_count}


def _when(value) -> datetime | None:
    if not value:
        return None
    if isinstance(value, datetime):
        d = value
    else:
        try:
            d = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        except ValueError:
            return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def week_numbers(applications: list[dict], outreach: list[dict], now: datetime | None = None) -> dict:
    """The few numbers Today shows in place of an Analytics page (PRD module review).

    Applied = applications marked applied (submitted_at); reply rate = replies to the
    emails sent in the last 30 days, None until one is sent."""
    from datetime import timedelta
    now = now or datetime.now(timezone.utc)
    sent_dates = [_when(a.get("submitted_at")) for a in applications]
    sent_dates = [d for d in sent_dates if d]
    mails = [o for o in outreach if _when(o.get("sent_at")) and now - _when(o.get("sent_at")) <= timedelta(days=30)]
    replied = [o for o in mails if o.get("state") == "replied" or o.get("replied_at")]
    return {
        "applied_total": len(sent_dates),
        "applied_this_week": sum(1 for d in sent_dates if now - d <= timedelta(days=7)),
        "emails_sent_30d": len(mails),
        "replies_30d": len(replied),
        "reply_rate": round(100 * len(replied) / len(mails)) if mails else None,
    }
