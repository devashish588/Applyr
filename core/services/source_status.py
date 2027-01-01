"""
What the latest discovery run read, skipped and failed to read, in plain words.

Built only from data already saved: the run's own summary (run_log.summary_json)
and the source list. Raw error text never leaves this module.
"""
from __future__ import annotations

import json
import re
from datetime import datetime, timedelta, timezone

STALE_AFTER = timedelta(hours=24)
# Runs of one pasted post or uploaded file search no sources, so they say nothing here.
_NOT_DISCOVERY = ["paste", "upload"]
_FINISHED = ("completed", "completed_empty", "completed_with_fallback", "succeeded", "success", "partial")

_SITE_NAMES = {
    "linkedin.com": "LinkedIn", "wellfound.com": "Wellfound", "indeed.com": "Indeed",
    "ycombinator.com": "Y Combinator", "weworkremotely.com": "We Work Remotely", "remoteok.com": "RemoteOK",
    "builtin.com": "Built In", "dice.com": "Dice", "glassdoor.com": "Glassdoor", "naukri.com": "Naukri",
    "remotive.com": "Remotive", "arc.dev": "Arc.dev", "fresherflow.in": "FresherFlow", "hirastra.com": "Hirastra",
}

_REASONS = {
    "TIMEOUT": "Timed out",
    "RATE_LIMITED": "Too many requests",
    "HTTP_ERROR": "Page not found or site error",
    "BLOCKED": "Blocked by the site",
    "ROBOTS_DISALLOWED": "The site's rules don't allow it",
    "AUTH": "Needs a sign-in or access key",
    "AUTH_REQUIRED": "Needs a sign-in or access key",
    "PAYMENT_REQUIRED": "A paid service has no credit left",
    "PARSER_ERROR": "The page could not be understood",
    "SCHEMA_CHANGED": "The page could not be understood",
    "UNSUPPORTED": "Applyr can't read this kind of page",
    "UNSUPPORTED_SOURCE": "Applyr can't read this kind of page",
    "NETWORK": "Could not connect",
    "NETWORK_ERROR": "Could not connect",
    "PROVIDER_ERROR": "AI services failed",
}
_UNKNOWN = "Failed for an unknown reason"


def aware(stamp) -> datetime | None:
    """A saved ISO time. Those without a time zone are this server's local time."""
    try:
        return datetime.fromisoformat(str(stamp)).astimezone()
    except ValueError:
        return None


def _iso(stamp) -> str | None:
    t = aware(stamp)
    return t.isoformat() if t else None


def site_name(name: str | None, host: str | None) -> str:
    """The proper name of a known job site, else the name the source was given."""
    h = (host or "").lower()
    for known, proper in _SITE_NAMES.items():
        if h == known or h.endswith("." + known):
            return proper
    return name or host or "Unknown site"


# ── One source's result ──────────────────────────────────────────────────────
def _ai_calls(result: dict) -> list[bool]:
    """One entry per AI service this source called: did it answer?"""
    return [str(a.get("final_category")).upper() == "SUCCESS" for a in result.get("provider_attempts") or []]


def _final_reason(result: dict) -> str:
    calls = _ai_calls(result)
    if calls and not any(calls):
        return _REASONS["PROVIDER_ERROR"]
    cat = result.get("failure_category")
    if cat == "HTTP_ERROR" and re.search(r"\b(404|410)\b", str(result.get("error") or "")):
        return "Page not found"
    return _REASONS.get(cat, _UNKNOWN)


def reason_for(result: dict) -> tuple[str, str | None]:
    """(why the source was not read, what happened to the search backup)."""
    first = result.get("primary_failure")
    if not first:
        return _final_reason(result), None
    return (_REASONS.get(first, _UNKNOWN),
            f"Web search was tried next and failed too: {_final_reason(result)}")


def _skip_reason(result: dict) -> str:
    if "fulltime_only" in str(result.get("error") or ""):
        return "Internship lists, and you chose full-time only"
    return "Left out by your preferences"


# ── The whole run ────────────────────────────────────────────────────────────
def _stale_warning(run: dict, now: datetime) -> list[dict]:
    end = aware(run.get("finished_at")) or aware(run.get("started_at"))
    if end is None or now - end < STALE_AFTER:
        return []
    hours = int((now - end).total_seconds() // 3600)
    gap = f"{hours} hours" if hours < 48 else f"{hours // 24} days"
    return [{"code": "stale", "text": f"No discovery run has finished for {gap}"}]


def _ai_warning(summary: dict) -> list[dict]:
    basic = summary.get("basic_scored")  # absent on runs saved before it was counted
    if basic:
        text = ("AI was unavailable for 1 job, so it got a basic score and cover letter" if basic == 1 else
                f"AI was unavailable for {basic} jobs, so they got basic scores and cover letters")
        return [{"code": "ai_down", "text": text}]
    calls = [ok for r in summary["sources"] for ok in _ai_calls(r)]
    if not calls or any(calls):
        return []
    text = "AI failed while searching for jobs in this run"
    if basic is None:
        text += ", so scores and cover letters may be the basic kind"
    return [{"code": "ai_down", "text": text}]


def _newer_run_warning(newer: list[dict], now: datetime) -> list[dict]:
    """newer: discovery runs started after the one shown, newest first."""
    from core.services.run_claim import NO_PROGRESS_MINUTES
    for run in newer:
        status = (run.get("status") or "").lower()
        if status in _FINISHED:
            continue
        started = aware(run.get("started_at"))
        going = status == "running" and started and now - started < timedelta(minutes=NO_PROGRESS_MINUTES)
        return [{"code": "running" if going else "unfinished", "at": _iso(run.get("started_at")),
                 "text": "A new run is in progress" if going else "A newer run did not finish"}]
    return []


def build_status(run: dict | None, newer: list[dict], sources: list, now: datetime) -> dict:
    summary = run["summary"] if run else {"sources": []}
    results = summary["sources"]
    by_id = {s.id: s for s in sources}

    def label(sid) -> str:
        s = by_id.get(sid)
        if s is None:
            return "A removed source"
        # Built In and Indeed are each read two ways; say which one this is.
        return site_name(s.name, s.host) + (" (web search)" if s.primary_mode == "SEARCH" else "")

    read, failed, skipped = [], [], {}
    for r in results:
        sid, cat = r.get("source_id"), r.get("failure_category")
        if cat in ("SUCCESS", "NO_RESULTS"):
            read.append({"id": sid, "name": label(sid), "jobs": int(r.get("jobs_found") or 0)})
        elif cat == "FILTERED":
            skipped.setdefault(_skip_reason(r), []).append(label(sid))
        else:
            reason, backup = reason_for(r)
            last = by_id[sid].last_success_at if sid in by_id else None
            failed.append({"id": sid, "name": label(sid), "reason": reason, "backup": backup, "last_worked": _iso(last)})

    in_run = {r.get("source_id") for r in results}
    rest = [s for s in sources if s.id not in in_run]
    off = [{"id": s.id, "name": label(s.id), "never_run": not s.last_run_at} for s in rest if not s.enabled]
    absent = [{"id": s.id, "name": label(s.id)} for s in rest if s.enabled]
    for group in (read, failed, off, absent):
        group.sort(key=lambda x: x["name"].lower())

    return {
        "run": {"run_id": run["run_id"], "started_at": _iso(run.get("started_at")),
                "finished_at": _iso(run.get("finished_at"))} if run else None,
        "warnings": ((_stale_warning(run, now) + _ai_warning(summary)) if run else []) + _newer_run_warning(newer, now),
        "counts": {"tried": len(results), "read": len(read), "skipped": sum(map(len, skipped.values())),
                   "failed": len(failed), "off": len(off), "not_in_run": len(absent)},
        "failed": failed,
        "skipped": [{"reason": why, "count": len(names), "names": sorted(names)} for why, names in skipped.items()],
        "read": read, "off": off, "not_in_run": absent,
    }


def _summary_with_sources(text) -> dict | None:
    try:
        summary = json.loads(text or "")
    except ValueError:
        return None
    return summary if isinstance(summary, dict) and summary.get("sources") else None


def latest_run_status() -> dict:
    from psycopg2.extras import RealDictCursor
    from core.services.job_source_service import get_job_source_service
    from db.db_client import get_db
    db = get_db()
    run, newer = None, []
    conn = db._conn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            cur.execute("SELECT run_id, triggered_by, started_at, finished_at, status FROM run_log "
                        "WHERE COALESCE(triggered_by, '') <> ALL(%s) ORDER BY started_at DESC LIMIT 30",
                        (_NOT_DISCOVERY,))
            for row in cur.fetchall():
                # A summary is large (770 sources), so read them one at a time, newest first.
                cur.execute("SELECT summary_json FROM run_log WHERE run_id = %s", (row["run_id"],))
                summary = _summary_with_sources(cur.fetchone()["summary_json"])
                if summary:
                    run = {**row, "summary": summary}
                    break
                newer.append(dict(row))
        conn.rollback()
    finally:
        db._put_conn(conn)
    return build_status(run, newer, get_job_source_service().list_sources(), datetime.now(timezone.utc))
