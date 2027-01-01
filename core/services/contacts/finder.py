"""Find the likely hiring contact and a checked work email for one job.

Checks the person first and the address second (PRD "How it works"),
so mailbox checks only run for a credible contact.
"""
from __future__ import annotations

import logging
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Callable, Optional

from core.services.contacts import fetch, mail_check, patterns, web_search
from core.services.contacts.job_reader import JobInfo, resolve_domain
from core.services.contacts.people import GATE, Evidence, Page, Person, company_pages, people_in_job_post, people_on_page, rank, score

logger = logging.getLogger(__name__)

MAX_AI_PAGES = 4
ALTERNATES = 2
STATUS_TEXT = {
    "published": "Found on a public company page or the job post",
    "verified": "The company's mail server says this mailbox exists",
    "unconfirmed": "Follows the company's address format, but the mail server wouldn't confirm it",
    "invalid": "The company's mail server says this mailbox doesn't exist",
}
DRAFT_ALLOWED = {"published", "verified", "unconfirmed"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _merge(into: dict[str, Person], people: list[Person], *, site: bool = False):
    for p in people:
        key = " ".join(p.name.lower().split())
        cur = into.get(key)
        if cur is None:
            p.on_company_site = p.on_company_site or site
            into[key] = p
            continue
        cur.in_job_post |= p.in_job_post
        cur.in_news |= p.in_news
        cur.on_company_site |= site or p.on_company_site
        cur.role = cur.role or p.role
        cur.email = cur.email or p.email
        cur.evidence.extend(e for e in p.evidence if e.source_url not in {x.source_url for x in cur.evidence})


def _pair_published(people: dict[str, Person], emails: list[str]):
    """Attach a published address to the person it plainly belongs to (jane.doe@ -> Jane Doe)."""
    for p in people.values():
        if p.email:
            continue
        for e in emails:
            if patterns.format_of(e, p.name):
                p.email = e
                break


def find_email(person: Person, domain: str, fmt: Optional[str], published: set[str],
               *, check: Callable = mail_check.check) -> dict:
    """Best address for a person, with an honest status. {} when nothing can be shown."""
    if person.email and patterns.on_domain(person.email, domain) and person.email in published:
        return {"email": person.email, "status": "published", "source": "published on a public page",
                "format": patterns.format_of(person.email, person.name), "checked_at": _now()}
    cands = patterns.candidates(person.name, domain, prefer=fmt)
    if not cands:
        return {}
    batch = mail_check.MAX_RCPT - 2
    res = check(domain, [a for _, a in cands[:batch]])
    if res.reachable and res.catch_all is False and len(cands) > batch \
            and not any(v == "accept" for v in res.results.values()):
        more = check(domain, [a for _, a in cands[batch:]])  # rarer formats, second round
        res.results.update(more.results)
    if res.reachable and res.catch_all is False:
        for f, a in cands:
            if res.results.get(a) == "accept":
                return {"email": a, "status": "verified", "source": "mail server check", "format": f, "checked_at": _now()}
        if all(res.results.get(a) == "reject" for _, a in cands):
            return {"email": cands[0][1], "status": "invalid", "source": "mail server check", "format": cands[0][0],
                    "checked_at": _now(), "note": "every usual address was refused"}
    if fmt:
        a = dict((f, e) for f, e in cands).get(fmt)
        if a and res.results.get(a) != "reject":
            why = ("the domain accepts every address" if res.catch_all else
                   res.note or "the mail server gave no clear answer")
            return {"email": a, "status": "unconfirmed", "source": f"company format ({fmt}) learned from its published addresses",
                    "format": fmt, "checked_at": _now(), "note": why}
    return {}


def _why_no_email(domain: str, fmt: Optional[str], check: Callable) -> str:
    res = check(domain, [])
    if not res.mx:
        return f"{domain} doesn't receive email."
    if res.catch_all:
        return (f"{domain} accepts every address, so its mail server can't confirm one, and the company "
                "hasn't published any addresses to learn its format from. Applyr won't guess.")
    if res.note == mail_check.BLOCKED_NOTE:
        return (f"No address for them is published, and this server can't ask {domain} whether one exists. "
                "Applyr won't guess: use the hiring inbox or LinkedIn.")
    if not res.reachable:
        return f"Couldn't reach {domain}'s mail server to check ({res.note or 'no answer'}). Applyr won't guess."
    return "None of the usual addresses could be confirmed. Applyr won't guess."


def run(info: JobInfo, *, progress: Callable[[str], None] = lambda s: None,
        suppressed: Callable[[str], bool] = lambda e: False,
        get=fetch.get, llm=None, check: Callable = mail_check.check, search: Optional[Callable] = None, extra=()) -> dict:
    """The whole search. `extra` are people already known from elsewhere. Returns a JSON-able result."""
    kw = {"llm": llm} if llm else {}
    progress("Reading the job")
    if not info.domain:
        progress("Finding the company's website")
        resolve_domain(info)
    domain = info.domain
    found: dict[str, Person] = {}
    _merge(found, list(extra))
    _merge(found, people_in_job_post(info, **kw))
    jd_emails = patterns.clean_emails(info.text, domain) if domain else patterns.clean_emails(info.text)

    pages: list[Page] = []
    if domain:
        progress(f"Reading {domain}'s team, about and careers pages")
        pages = company_pages(domain, get=get)
        ranked_pages = sorted(pages, key=lambda pg: sum(w in pg.url.lower() for w in ("team", "about", "people", "leadership", "contact", "careers")), reverse=True)
        progress("Looking for people named on those pages")
        for pg in ranked_pages[:MAX_AI_PAGES]:
            _merge(found, people_on_page(pg.text, pg.url, info.company, **kw), site=True)

    published = set(jd_emails) | {e for pg in pages for e in pg.emails}
    published = {e for e in published if not suppressed(e)}
    _pair_published(found, sorted(published))
    named_pairs = [(p.email, p.name) for p in found.values() if p.email]
    learned = patterns.learn_format(named_pairs)
    format_source = "the company's own pages" if learned else None
    if not learned and domain and found:
        progress("Looking for addresses the company has published elsewhere")
        web = (search or web_search.published_addresses)(domain, info.company)
        pairs = []
        known_names = [p.name for p in found.values()]
        for w in web:
            for n in w["names"] + known_names:  # a name printed beside it, or a person we found
                if patterns.format_of(w["email"], n):
                    pairs.append((w["email"], n))
                    break
        learned = patterns.learn_format(pairs)
        if learned:
            format_source = "addresses published on other public pages"
        elif len(web) >= 3:
            hint = patterns.guess_format_from_locals(w["email"] for w in web)
            if hint:
                learned, format_source = (hint, len(web)), "the shape of published addresses (weak)"
    fmt = learned[0] if learned else None

    people = rank([score(p, info) for p in found.values()])
    credible = [p for p in people if p.score >= GATE]
    result: dict = {
        "job": info.public(), "domain": domain, "contact": None, "alternates": [],
        "format": {"name": fmt, "examples": learned[1], "source": format_source} if learned else None,
        "people_considered": len(people), "pages_read": [pg.url for pg in pages],
        "fallback": None, "notes": list(info.notes), "finished_at": _now(),
    }

    if domain and credible:
        progress("Checking addresses with the company's mail server")
    for i, p in enumerate(credible[: 1 + ALTERNATES]):
        email = find_email(p, domain, fmt, published, check=check) if domain else {}
        if email and suppressed(email["email"]):
            email = {}
        entry = {"name": p.name, "role": p.role, "score": p.score, "reasons": p.reasons,
                 "evidence": [asdict(e) for e in p.evidence[:4]], "email": email or None}
        if not email and domain:
            entry["email_note"] = _why_no_email(domain, fmt, check)
        if email:
            entry["email"]["status_text"] = STATUS_TEXT[email["status"]]
            entry["email"]["draft_allowed"] = email["status"] in DRAFT_ALLOWED
        if i == 0:
            result["contact"] = entry
        else:
            result["alternates"].append(entry)

    # F6: no usable contact -> published hiring inbox or careers page, never a guess
    usable = result["contact"] and result["contact"].get("email") and result["contact"]["email"]["draft_allowed"]
    if not usable:
        inbox = next((e for e in sorted(published) if patterns.is_role_inbox(e)), None)
        careers = next((pg.url for pg in pages if any(w in pg.url.lower() for w in ("careers", "jobs"))), None)
        if inbox or careers or info.url:
            result["fallback"] = {
                "inbox": {"email": inbox, "status": "published", "status_text": STATUS_TEXT["published"],
                          "draft_allowed": True, "source": "published hiring inbox", "checked_at": _now()} if inbox else None,
                "careers_url": careers or info.url or None,
            }
        if not credible:
            result["notes"].append("No one named on the job post or the company's site clearly hires for this role.")
    progress("Done")
    return result
