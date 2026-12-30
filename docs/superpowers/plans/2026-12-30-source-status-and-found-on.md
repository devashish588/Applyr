# Source status and "Found on" Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show which sources the latest run did not read and why, say on every job where it was found, warn when discovery or AI is down, and let only the owner change sources.

**Architecture:** Two small read-only services build the answers from data already saved (`run_log.summary_json`, `job_sources`, `job_source_attributions`). Thin Flask endpoints return them, and the React screens print the words the server chose.

**Tech Stack:** Flask, psycopg2, PostgreSQL, pytest; React, TanStack Query, Tailwind.

**Spec:** `docs/superpowers/specs/2026-12-30-source-status-and-found-on-design.md`

## Global Constraints

- No database migration, new page, new dependency or paid service.
- Tests use `applyr_test` through `TEST_DATABASE_URL` only. Never read `.env`.
- Reasons are plain words. Raw errors never reach the screen.
- Saved times without a time zone are the server's local time (as in `run_claim._age`); the API returns them with an offset.
- No personal data in commits.

## Review Focus

- A source deleted since the run: still counted, named "A removed source".
- A run row with broken or empty `summary_json`: skipped, the next older run is used.
- A saved link that is not http(s): no link is returned.
- The owner check cannot reach the database: the change is refused, not allowed.
- A run that is still going: "in progress", never "did not finish".

### Task 1: Latest-run summary and warnings

**Files:** Create `core/services/source_status.py`, `tests/test_source_status.py`. Modify `ui/app.py`, `pipeline/orchestrator.py`.

**Interfaces — Produces:**
- `site_name(name: str | None, host: str | None) -> str`
- `aware(stamp) -> datetime | None`
- `reason_for(result: dict) -> tuple[str, str | None]` (reason, backup line)
- `build_status(run: dict | None, newer: list[dict], sources: list, now: datetime) -> dict`
- `latest_run_status() -> dict`; `GET /api/sources/latest-run` returns it with `success: true`.
- Run summaries gain `basic_scored: int`.

- [ ] Write tests for every group and reason, both warnings on each side of their limits, a newer unfinished or running run, no runs, and the Review Focus lines above. Run: they fail on import.
- [ ] Implement the service, then the endpoint and the counter. Run: `pytest tests/test_source_status.py` passes.
- [ ] Commit.

### Task 2: "Found on" for each job

**Files:** Create `core/services/found_on.py`, `tests/test_found_on.py`. Modify `ui/app.py`.

**Interfaces — Consumes:** `site_name`, `aware`. **Produces:**
- `add_found_on(jobs: list[dict]) -> None`, setting `job["found_on"]` to `{name, through_search, url, first_seen, others}` or `None`
- `/api/jobs/<id>/sources` rows gain `label` and `through_search`.

- [ ] Write tests: one source, several, search, no record, pasted job, duplicate job, unsafe link, and one query for many jobs. Run: they fail.
- [ ] Implement and call it from `/api/jobs` and `/api/jobs/<id>`. Run: they pass.
- [ ] Commit.

### Task 3: Only the owner changes sources

**Files:** Create `tests/test_source_owner.py`. Modify `core/services/auth_service.py`, `ui/app.py`.

**Interfaces — Produces:** `auth_service.is_owner(user_id: int | None) -> bool`; `GET /api/job-sources` gains `can_edit: bool`.

- [ ] Write tests for add, edit, delete and test as the owner (allowed), another account (403), signed out (401), and local without sign-in (allowed), plus a database failure (403). Run: they fail.
- [ ] Implement. Run: they pass.
- [ ] Commit.

### Task 4: Screens

**Files:** Create `frontend/src/components/sources/latest-run-card.tsx`, `frontend/src/components/jobs/found-on.tsx`. Modify `api/job_sources.ts`, `types/api.ts`, `pages/pipeline.tsx`, `pages/settings.tsx`, `pages/discover-jobs.tsx`, `pages/job-detail.tsx`.

**Interfaces — Consumes:** the three responses above.

- [ ] Put the summary card at the top of "Sources and runs"; remove "Source Health" and "Source Diagnostics".
- [ ] Show "Found on" in the job list, the side panel and the full job page.
- [ ] Hide the add, switch, test and delete controls unless `can_edit`.
- [ ] Run `npm run build` and `npm run lint`, then look at each screen in a browser with seeded data.
- [ ] Commit.

### Task 5: Whole-branch check

- [ ] Run the CI test command, and compare any failure with `origin/main`.
- [ ] Review the full diff, push as `devashish588`, open the pull request. Do not merge.
