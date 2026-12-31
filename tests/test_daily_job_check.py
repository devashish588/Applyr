"""The daily "is this job still open?" check runs from GitHub Actions: the hosted
backend has its in-process scheduler switched off, so nothing else would run it."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
WORKFLOWS = ROOT / ".github" / "workflows"


def _scheduled_workflow_running(script: str) -> str:
    found = [text for p in WORKFLOWS.glob("*.yml")
             if script in (text := p.read_text(encoding="utf-8")) and re.search(r"^  schedule:", text, re.M)]
    assert len(found) == 1, f"{len(found)} scheduled workflows run {script}"
    return found[0]


def test_the_check_runs_every_day():
    workflow = _scheduled_workflow_running("scripts/refresh_job_trust.py")
    crons = re.findall(r'^\s+- cron: "(\S+) (\S+) (\S+) (\S+) (\S+)"', workflow, re.M)
    assert [c[2:] for c in crons] == [("*", "*", "*")]


def test_the_check_never_overlaps_a_discovery_run():
    group = re.compile(r"^concurrency:\n  group: (\S+)\n  cancel-in-progress: false", re.M)
    check = group.search(_scheduled_workflow_running("scripts/refresh_job_trust.py"))
    discovery = group.search(_scheduled_workflow_running("scripts/run_scheduled_discovery.py"))
    assert check and discovery and check.group(1) == discovery.group(1)
