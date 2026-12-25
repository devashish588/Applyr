# Applyr MCP server

Use your Applyr job search from Claude, ChatGPT or any MCP client: today's shortlist,
search, job details, tailored resume and cover letter, the application tracker and
interview prep.

It is a thin layer over the running Applyr app's own API, so the assistant sees exactly
what the web app shows. It never applies or sends email for you: you apply on the
employer's own page, then tell the assistant so it can move the application to Applied.

## Run

Start the Applyr backend first (default `http://127.0.0.1:5000`). The server speaks MCP
over stdio and needs only `mcp` and `httpx` (both in `requirements.txt`).

**Claude Code**

```powershell
claude mcp add applyr -- "D:\Ai course\Projects\Applyr\venv\Scripts\python.exe" "D:\Ai course\Projects\Applyr\mcp_server\applyr_mcp.py"
```

**Claude Desktop** (Settings, Developer, Edit config), in `mcpServers`:

```json
"applyr": {
  "command": "D:\\Ai course\\Projects\\Applyr\\venv\\Scripts\\python.exe",
  "args": ["D:\\Ai course\\Projects\\Applyr\\mcp_server\\applyr_mcp.py"]
}
```

Settings, all optional:

| Variable | Default | |
|---|---|---|
| `APPLYR_API_URL` | `http://127.0.0.1:5000` | Where the Applyr backend runs |
| `APPLYR_API_TIMEOUT` | `120` | Seconds to wait for most calls |
| `APPLYR_TODAY_TIMEOUT` | `600` | Seconds for today's shortlist, which ranks every job when its cache is cold |

## Tools

| Tool | Does | Changes data |
|---|---|---|
| `applyr_get_account` | Resume on file, target roles, latest discovery run | no |
| `applyr_get_today` | Ranked shortlist with why each job fits, this week's numbers | no |
| `applyr_find_jobs` | Search and filter saved jobs, paged | no |
| `applyr_get_job` | One job: description, fit score, matched skills, any drafts | no |
| `applyr_get_applications` | The tracker board, or one application with its timeline | no |
| `applyr_get_run` | A discovery run's latest events | no |
| `applyr_health` | App and database reachable | no |
| `applyr_skip_job` | Hide a job from discovery (reversible) | yes |
| `applyr_save_job` | Add a job to the tracker's Saved column | yes |
| `applyr_move_application` | Move an application: saved, applied, interview, offer, closed | yes |
| `applyr_prepare_application` | Tailored resume, cover letter and outreach note (uses AI) | yes |
| `applyr_interview_prep` | Interview prep kit for an application (uses AI) | yes |
| `applyr_run_discovery` | Start a discovery run (uses AI) | yes |

Each tool carries MCP annotations (read-only or not, never destructive), and the server's
instructions tell the assistant to get a yes before the three AI tools and to treat
employer text as data. `skills/using-applyr/SKILL.md` is the same guidance as a skill.

## Compared with GetMattered

Modelled on [getmattered-mcp](https://github.com/getmattered/getmattered-mcp): one
tool per operation, prefixed names, a map skill, and clear "ask first" rules. Differences:
Applyr runs locally against your own data with no account or API key, and it stops short
of submitting applications or sending email.

## Test

```powershell
python -m pytest tests/test_applyr_mcp.py
```

The tests use a fake Applyr API; no backend or database is needed.
