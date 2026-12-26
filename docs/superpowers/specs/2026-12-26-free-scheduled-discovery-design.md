# Free scheduled discovery and honest deploys: design

## Intent

Applyr's hosting has to stay at $0. `render.yaml` declares a Render Cron Job
(`applyr-discovery`) as `plan: free`, but Render has no free cron plan: every
cron job is billed at least $1/month. The cron's schedule is also 30 minutes
off the times its comment gives. `TAVILY_API_KEY` is not declared anywhere, so
search-based sources fail with AUTH. And CI's deploy jobs show green when
nothing was deployed. Scheduled discovery should run four times a day for $0,
and deploys should report what actually happened.

## Goals

- Scheduled discovery runs at 09:00, 12:00, 15:00 and 18:00 IST at no cost.
- Search sources and AI calls have their keys, both in scheduled runs and in
  the web service.
- A missing deploy hook is visible on the CI run.
- The rule for which AI keys a scheduled run uses is written down.

## Non-goals

- No change to how AI keys are resolved (`core/ai/keys.py`): documented only.
- No change to the discovery pipeline or to `scripts/run_scheduled_discovery.py`.

## Anti-goals

- Anything that bills money, Render cron included.
- A scheduled run that fails without anyone seeing it.
- Personal data (profile name, resume details) printed in public Actions logs:
  the repo is public, so its Actions logs are too.

## Approaches

1. **GitHub Actions runs the script directly against Neon (chosen).** Free:
   the repo is public, and public repos get unlimited minutes on standard
   runners. A run takes 15–60 minutes, well under Actions' 6-hour job limit.
   Costs: GitHub's scheduled runs often start 5–20 minutes late and can be
   skipped at busy times. Scheduled workflows are turned off after 60 days
   with no repo activity. The secrets live in GitHub as well as Render.
2. **Actions wakes the Render web service and starts the run there.** Logs
   and secrets stay on Render, but it needs a token check on the trigger
   endpoint, has a cold start, and a deploy or restart kills a run in
   progress.
3. **No schedule, "Run now" only.** Free and simple, but loses the four
   daily runs.

The user picked approach 1.

## Design

- **New workflow `.github/workflows/scheduled-discovery.yml`.**
  - Triggers: `schedule: "30 3,6,9,12 * * *"` (UTC), which is 09:00, 12:00,
    15:00 and 18:00 IST, plus `workflow_dispatch` for manual runs.
  - Runs only on `devashish588/Applyr`, never on forks. A concurrency group
    stops runs from overlapping (the script's advisory lock backs this up).
    Timeout: 75 minutes.
  - Python 3.13, `pip install -r requirements.txt`, then the script.
  - If `DATABASE_URL` or `SECRET_KEY` is missing, the job fails with
    `::error::`. A missing `TAVILY_API_KEY` gives a `::warning::`. If no AI
    key is set, a `::warning::` says runs will rely on keys saved in Settings,
    which works only on a single-account install.
  - The script's output goes to a file that is never uploaded. The log shows
    only the script's own status lines (run started, finished with status,
    skipped, timed out). The job keeps the script's exit code, so a failed
    run turns red.
- **`render.yaml`.**
  - Remove the `applyr-discovery` cron block.
  - Rewrite the header comment: the web service and static site are free;
    scheduled discovery runs from GitHub Actions; Render cron jobs cost money.
  - Add `TAVILY_API_KEY` and `GROQ_API_KEY`, `OPENROUTER_API_KEY`,
    `GEMINI_API_KEY` (all `sync: false`) to `applyr-backend`.
  - Add a comment explaining which AI keys a scheduled run uses.
- **README deployment section.**
  - Render free services plus the Actions schedule.
  - The repo secrets to add. `SECRET_KEY` must equal the backend's value on
    Render, or keys saved in Settings can't be decrypted.
  - The AI key rule for scheduled runs: an account's saved keys are used only
    when the install has exactly one account; otherwise the server's env keys
    are used.
  - The two GitHub caveats: late starts, and the 60-day auto-disable.
- **`ci.yml`.** When the deploy-hook secret is missing, `deploy-staging` and
  `deploy-production` print a `::warning::` annotation and exit 0. Main is
  not blocked, but the run summary shows that nothing was deployed.

## Left to the builder

- The exact wording of the comments and README text.
- How to filter the script's status lines out of the log, for example by
  logger name or message pattern.
