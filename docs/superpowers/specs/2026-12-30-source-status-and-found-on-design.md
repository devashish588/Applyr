# Source status and "Found on": design

Date: 2026-12-30. Status: approved.

## Why

Applyr reads about 770 job sources per run, but nobody can easily see which ones
were not read, or where a job came from. The data is already saved; the screens
do not show it well:

- "Sources and runs" shows source results only for a run opened in that browser
  session, so scheduled runs never appear.
- Settings lists every source in technical words, with no summary.
- When a source fails and the search backup fails too, only the backup's error is
  shown. A timed-out board reads "All AI providers unavailable".
- Sources skipped on purpose are coloured and dated as failures.
- The job list shows a web address (`boards.greenhouse.io`), and the full job page
  shows nothing.
- Any signed-in person can switch off or delete a source for everyone.
- When discovery fails before it reaches the database, nothing is saved, so an old
  run looks current. This happened from 26 to 29 December.
- When AI is down, scoring quietly switches to simple rules and basic cover
  letters, and the run still says it succeeded.

## Goals

1. Answer "what was not scraped, and why?" at a glance, for the latest run.
2. Say on every job where it was found.
3. Let only the owner change sources.
4. Warn when discovery has not run, and when AI was down.

## Not included

- No new page, no database migration, no new service or paid hosting.
- No scraping of LinkedIn, Wellfound, Glassdoor, Dice or Arc.dev directly.
- No retries, no fix for individual failing sources, no AI key changes.
- `/api/pipeline/logs/<run_id>` having no owner check is a separate problem.

## Approaches considered

| Approach | Trade-off |
|---|---|
| **Top of "Sources and runs" (chosen)** | Reuses the tab meant for this and the saved run data |
| Separate "source health" page | More navigation, repeats the same tab |
| Only tidy the Settings list | Smallest change, but scheduled runs stay hidden |

## Design

### 1. Latest-run summary

    Last run: today 16:38 · 770 tried · 754 read · 7 skipped · 9 failed
    Not scraped
      Intel       Too many requests           last worked 24 Dec
      Icon        Page not found or site error  last worked 24 Dec
      7 internship lists   Skipped: you chose full-time only
    > 113 switched off     > 754 read

- A new read-only endpoint, `GET /api/sources/latest-run`, uses the newest saved
  run whose summary contains source results. Runs without them, such as a pasted
  post, are ignored. If a newer run did not finish, one line says so.
- Each source falls in exactly one group:

| Group | Rule |
|---|---|
| Read | Answered, with or without matching jobs |
| Skipped | Result is `FILTERED` |
| Failed | Any other result |
| Switched off | Not enabled; shows "never run" when it has no earlier run |
| Not in this run | Enabled, but absent from the run, for example just added |

- The reason comes from the first failure (`primary_failure`) when there is one,
  otherwise from the final result. If the search backup also failed, a second,
  smaller line says so.
- Reasons are plain words: timed out, too many requests, page not found, blocked
  by the site's rules, AI services failed, and so on. An unknown code shows
  "Failed for an unknown reason", never a raw error.
- Failed sources are listed by name. Skipped sources with the same reason are
  combined. "Read" and "Switched off" start closed.
- The saved data does not keep the exact web error once the search backup has run,
  so a missing page reads "Page not found or site error" unless the code is known.
- Two warnings appear above the summary:
  - **Discovery has not run.** Shown when no discovery run has finished for 24
    hours: "No discovery run has finished for 4 days".
  - **AI was unavailable.** Each run now counts the jobs scored without AI:
    "AI was unavailable for 10 jobs, so they got basic scores and cover letters".
    Older runs have no count; if every AI call failed while searching, they say
    the scores and cover letters may be basic.
- This replaces the "Source Health" and "Source Diagnostics" boxes on that tab.

### 2. "Found on" for each job

`Found on Databricks careers page · 30 Dec · +2 more`

- `/api/jobs` and the single-job endpoint return a small `found_on` value (name,
  how it was found, link, date first seen, number of other sources). The list
  gets it in one query for the page, not one request per job.
- Shown in the job list and at the top of the full job page. "+2 more" opens the
  full list, which the Jobs side panel already has.
- Wording: company boards say "<Company> careers page"; job sites use their proper
  name; jobs found by search add "through web search".
- Jobs with no saved source record fall back to the site name already stored on
  the job. A date is shown only when it is known.

### 3. Only the owner changes sources

- Adding, editing, deleting and testing a source is refused (403) for everyone
  except the owner. Other people see the list without the buttons.
- The owner is the oldest account, so no new setting is needed. A local install
  without sign-in keeps working as now.
- Before release, confirm that the oldest live account is the real owner's.
- Known limit: if the owner deletes their account, the next oldest takes over.

### 4. Live data clean-up, done separately

Remove the three `example.com` test sources and switch off the duplicate Built In
and Wellfound search entries. This changes production data, so the exact list is
shown to the owner first and nothing runs without a yes.

## Testing

- Endpoint: every group and reason, a run with no sources, an unfinished newer
  run, no runs at all, a first failure hidden by a failed backup, and both warnings
  on each side of their limits.
- `found_on`: one source, several, search, no record, and a duplicate job; the
  list must use one query however many jobs it shows.
- Permissions: owner, another account, signed out, and local without sign-in.
- Tests use the isolated `applyr_test` database only. The frontend has no test
  runner, so check it with the type check, lint, build and a look in the browser.

## Left to the builder

File layout, exact spacing and colours (follow the existing cards), and how saved
times, which carry no time zone, are turned into the viewer's local time.
