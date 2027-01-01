"""Phase 3: seed the shared job_sources pool with real, verified ATS company boards.

Greenhouse/Lever/Ashby/Workday are first-class structured API sources (clean, keyless,
documented — no scraping ToS risk). Each URL below was verified live before
being added: fetched via core.services.job_source_adapters.ats_adapter and
confirmed to return a non-empty job list.

Run once (idempotent — JobSourceService.upsert dedups by host+url):
    venv/Scripts/python.exe scripts/seed_ats_job_sources.py
"""
from __future__ import annotations

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.services.github_job_lists import GITHUB_LISTS
from core.services.job_source_service import get_job_source_service

# Boards were picked for AI/ML/software roles with openings in India; each
# board is ranked against the user's roles (core/services/relevance.py), so
# only matching postings are kept. Verified live 2026-12-21.
GREENHOUSE_BOARDS = [
    ("https://boards.greenhouse.io/databricks", "Databricks"),
    ("https://boards.greenhouse.io/anthropic", "Anthropic"),
    ("https://boards.greenhouse.io/rubrik", "Rubrik"),
    ("https://boards.greenhouse.io/inmobi", "InMobi"),
    ("https://boards.greenhouse.io/razorpaysoftwareprivatelimited", "Razorpay"),
    ("https://boards.greenhouse.io/groww", "Groww"),
    ("https://boards.greenhouse.io/druva", "Druva"),
]

# Media/auction boards from the first seed: no software or AI roles near the
# user. Turned off (not deleted) so their history stays.
RETIRED_BOARDS = [
    "https://boards.greenhouse.io/thenewyorktimes",
    "https://boards.greenhouse.io/forbes",
    "https://boards.greenhouse.io/sothebys",
]

LEVER_BOARDS = [
    ("https://jobs.lever.co/ro", "Ro"),
    ("https://jobs.lever.co/entrata", "Entrata"),
    ("https://jobs.lever.co/thinkahead", "AHEAD"),
    ("https://jobs.lever.co/flowlife", "Flow"),
    ("https://jobs.lever.co/distro", "Distro"),
    ("https://jobs.lever.co/paytm", "Paytm"),
    ("https://jobs.lever.co/meesho", "Meesho"),
    ("https://jobs.lever.co/zeta", "Zeta"),
    ("https://jobs.lever.co/cred", "CRED"),
    ("https://jobs.lever.co/fampay", "FamPay"),
]

ASHBY_BOARDS = [
    ("https://jobs.ashbyhq.com/ramp", "Ramp"),
    ("https://jobs.ashbyhq.com/linear", "Linear"),
    ("https://jobs.ashbyhq.com/notion", "Notion"),
    ("https://jobs.ashbyhq.com/openai", "OpenAI"),
    ("https://jobs.ashbyhq.com/posthog", "PostHog"),
    ("https://jobs.ashbyhq.com/runway", "Runway"),
    ("https://jobs.ashbyhq.com/render", "Render"),
    ("https://jobs.ashbyhq.com/sarvam", "Sarvam AI"),
    ("https://jobs.ashbyhq.com/elevenlabs", "ElevenLabs"),
    ("https://jobs.ashbyhq.com/atlan", "Atlan"),
]

# FresherFlow: verified fresher jobs from Indian company career portals.
FEEDS = [
    ("https://cdn.fresherflow.in/feeds/feed-index.json", "FresherFlow — India fresher jobs"),
    ("https://hirastra.com/jobs", "Hirastra — India fresher jobs"),
]

# Job boards read through JobSpy (core/services/jobspy_source.py), searched by
# the user's roles near their city. LinkedIn starts off: it blocks quickly
# (HTTP 429); turn it on in Settings > Job sources if you want it.
JOBSPY_BOARDS = [
    ("https://in.indeed.com/jobspy", "Indeed (JobSpy)", True),
    ("https://www.naukri.com/jobspy", "Naukri (JobSpy)", True),
    ("https://www.linkedin.com/jobs/jobspy", "LinkedIn (JobSpy)", False),
]

# Workday tenants: {tenant}.wd{N}.myworkdayjobs.com/{site}, read via the public
# /wday/cxs/ JSON API (verified live 2026-12-21, 25 jobs each with descriptions).
WORKDAY_BOARDS = [
    ("https://salesforce.wd12.myworkdayjobs.com/External_Career_Site", "Salesforce"),
    ("https://intel.wd1.myworkdayjobs.com/External", "Intel"),
    ("https://adobe.wd5.myworkdayjobs.com/external_experienced", "Adobe"),
]


def main():
    svc = get_job_source_service()
    added = 0
    # Community GitHub job lists (SimplifyJobs etc.): internship/new-grad
    # direct apply links, parsed by core/services/github_job_lists.py.
    lists = [(url, name) for url, (name, _type) in GITHUB_LISTS.items()]
    for url, name in GREENHOUSE_BOARDS + LEVER_BOARDS + ASHBY_BOARDS + WORKDAY_BOARDS + lists:
        s = svc.upsert(url, name=name, enabled=True)
        print(f"  {s.id:40s} {s.source_role:10s} {s.url}")
        added += 1
    for url, name in FEEDS:
        s = svc.upsert(url, name=name, enabled=True)
        print(f"  {s.id:40s} {s.source_role:10s} {s.url}")
        added += 1
    for url, name, enabled in JOBSPY_BOARDS:
        s = svc.upsert(url, name=name, enabled=enabled, source_type="jobspy")
        print(f"  {s.id:40s} {s.source_role:10s} {s.url}{'' if enabled else '  (off)'}")
        added += 1
    retired = 0
    for s in svc.list_sources():
        if s.url.rstrip("/") in RETIRED_BOARDS and s.enabled:
            svc.set_enabled(s.id, False)
            retired += 1
    print(f"\nSeeded/updated {added} job sources; turned off {retired} retired boards.")


if __name__ == "__main__":
    main()
