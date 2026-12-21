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

from core.services.job_source_service import get_job_source_service

GREENHOUSE_BOARDS = [
    ("https://boards.greenhouse.io/thenewyorktimes", "The New York Times"),
    ("https://boards.greenhouse.io/forbes", "Forbes"),
    ("https://boards.greenhouse.io/sothebys", "Sotheby's"),
]

LEVER_BOARDS = [
    ("https://jobs.lever.co/ro", "Ro"),
    ("https://jobs.lever.co/entrata", "Entrata"),
    ("https://jobs.lever.co/thinkahead", "AHEAD"),
    ("https://jobs.lever.co/flowlife", "Flow"),
    ("https://jobs.lever.co/distro", "Distro"),
]

ASHBY_BOARDS = [
    ("https://jobs.ashbyhq.com/ramp", "Ramp"),
    ("https://jobs.ashbyhq.com/linear", "Linear"),
    ("https://jobs.ashbyhq.com/notion", "Notion"),
    ("https://jobs.ashbyhq.com/openai", "OpenAI"),
    ("https://jobs.ashbyhq.com/posthog", "PostHog"),
    ("https://jobs.ashbyhq.com/runway", "Runway"),
    ("https://jobs.ashbyhq.com/render", "Render"),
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
    for url, name in GREENHOUSE_BOARDS + LEVER_BOARDS + ASHBY_BOARDS + WORKDAY_BOARDS:
        s = svc.upsert(url, name=name, enabled=True)
        print(f"  {s.id:40s} {s.source_role:10s} {s.url}")
        added += 1
    print(f"\nSeeded/updated {added} ATS job sources.")


if __name__ == "__main__":
    main()
