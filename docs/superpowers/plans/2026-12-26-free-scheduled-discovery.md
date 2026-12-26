# Free Scheduled Discovery Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Run scheduled discovery for $0 from GitHub Actions, declare the
missing keys, and make missing deploy hooks visible in CI.

**Architecture:** A scheduled GitHub Actions workflow runs
`scripts/run_scheduled_discovery.py` against Neon. It replaces the paid Render
cron, so `render.yaml` keeps only the free web service and static site. Config
and docs only: no application code changes.

**Tech Stack:** GitHub Actions, Render Blueprint YAML, Python 3.13.

**Spec:** `docs/superpowers/specs/2026-12-26-free-scheduled-discovery-design.md`

## Global Constraints

- Schedule: `30 3,6,9,12 * * *` (UTC), which is 09:00, 12:00, 15:00 and 18:00 IST.
- Nothing billed: no Render cron, no paid plan anywhere.
- Public Actions logs must not show pipeline output (profile name, resume details).
- AI key resolution (`core/ai/keys.py`) is unchanged: documented only.

## Review Focus

- `DATABASE_URL` or `SECRET_KEY` secret missing: the run must fail red, never pass green.
- The script exits 1 (FAILED or TIMED_OUT): the job must fail. A pipe or
  `grep` must not swallow the exit code.
- `grep` finds no status lines, for example when the script crashes on import:
  the job still shows the script's exit code, plus a hint that output was
  withheld.
- A fork with Actions turned on: the schedule must not run there.
- A run that overlaps the next one: the concurrency group queues it, and the
  script's advisory lock makes the late run skip.

---

### Task 1: Scheduled discovery workflow

**Files:**
- Create: `.github/workflows/scheduled-discovery.yml`

- [ ] **Step 1:** Write the workflow:
  - Triggers: `schedule` with the cron above, and `workflow_dispatch`.
  - Job guard: `if: github.repository == 'devashish588/Applyr'`.
  - `concurrency: { group: scheduled-discovery, cancel-in-progress: false }`.
  - `timeout-minutes: 75`.
  - `actions/setup-python@v5` with Python 3.13 and pip cache, then
    `pip install -r requirements.txt`.
  - Env from secrets: `DATABASE_URL`, `SECRET_KEY`, `TAVILY_API_KEY`,
    `GROQ_API_KEY`, `OPENROUTER_API_KEY`, `GEMINI_API_KEY`.
  - A check step:
    - `::error::` plus exit 1 if `DATABASE_URL` or `SECRET_KEY` is empty.
    - `::warning::` if `TAVILY_API_KEY` is empty.
    - `::warning::` if all three AI keys are empty.
  - Run step: run the script with its output going to `discovery.log`, and
    keep its exit code. Print only the lines matching
    `Started run|finished:|Skipped|did not finish|Could not mark`. If nothing
    matched, add a note that the output was withheld. Exit with the script's
    code. Never upload `discovery.log`.
- [ ] **Step 2:** Validate the YAML, and check the filter with a fake log that
  holds a profile line and a status line. Only the status line should print.
- [ ] **Step 3:** Commit.

### Task 2: render.yaml and README

**Files:**
- Modify: `render.yaml`
- Modify: `README.md` (add a "Deploying (free)" section after Local Development)

- [ ] **Step 1:** In `render.yaml`:
  - Remove the cron block and rewrite the header comment.
  - Add `TAVILY_API_KEY`, `GROQ_API_KEY`, `OPENROUTER_API_KEY` and
    `GEMINI_API_KEY` (`sync: false`) to `applyr-backend`.
  - Add the AI key rule comment.
- [ ] **Step 2:** In the README:
  - The Render services.
  - The repo secrets list. `SECRET_KEY` must match Render's.
  - The AI key rule.
  - The late-start and 60-day caveats.
  - How to start a run by hand.
- [ ] **Step 3:** Validate `render.yaml` parses and has no `type: cron`. Commit.

### Task 3: Deploy-hook warnings

**Files:**
- Modify: `.github/workflows/ci.yml`

- [ ] **Step 1:** In `deploy-staging` and `deploy-production`, change the
  missing-secret `echo` to `echo "::warning title=Not deployed::..."`, still
  followed by `exit 0`.
- [ ] **Step 2:** Validate the YAML. Commit.
