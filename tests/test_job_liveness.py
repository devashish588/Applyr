"""Daily live check (PRD phase 4): every shown job checked, per-job APIs, re-listed jobs.

No network or database: the job list, the HTTP helpers and the save step are faked.
"""
from contextlib import contextmanager
from datetime import datetime, timedelta

import pytest

import core.services.job_liveness as lv
import core.services.job_source_adapters as ad


def _run(monkeypatch, rows, http_get=None, http_json=None, generic_limit=150, shown_where="TRUE"):
    saved = {"open": [], "closed": [], "dates": []}

    class Cur:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def execute(self, sql, params=None): self.sql = sql
        def fetchall(self): return rows

    class Conn:
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def cursor(self): return Cur()

    @contextmanager
    def connect():
        yield Conn()

    def fake_save(_connect, _now, open_ids, closed_ids, dates):
        saved["open"] += open_ids; saved["closed"] += closed_ids; saved["dates"] += dates

    monkeypatch.setattr(lv, "_save", fake_save)
    monkeypatch.setattr(lv.time, "sleep", lambda s: None)
    monkeypatch.setattr(ad, "_http_get", http_get or (lambda url: (200, "<html></html>", None)))
    monkeypatch.setattr(ad, "_http_json", http_json or (lambda m, url, body=None, check_robots=True: (500, None, "HTTP_ERROR")))
    out = lv.check_liveness(connect, generic_limit=generic_limit, shown_where=shown_where)
    return out, saved


def _local(hours_ago):
    return (datetime.now() - timedelta(hours=hours_ago)).isoformat()


def test_shown_jobs_are_never_cut_by_the_page_check_cap(monkeypatch):
    rows = [(i, f"https://careers.acmecorp.in/job/{i}", None, i <= 3) for i in range(1, 7)]
    out, saved = _run(monkeypatch, rows, generic_limit=0)
    assert sorted(saved["open"]) == [1, 2, 3]          # the 3 shown jobs, despite a cap of 0
    assert out["generic_skipped"] == 3


def test_blocked_sites_count_as_live_only_when_relisted_today(monkeypatch):
    rows = [(1, "https://www.indeed.com/viewjob?jk=a", _local(3), True),
            (2, "https://www.indeed.com/viewjob?jk=b", _local(60), True)]
    out, saved = _run(monkeypatch, rows)
    assert saved["open"] == [1] and saved["closed"] == [] and out["relisted"] == 1


def test_workday_job_checked_through_its_api(monkeypatch):
    calls = []

    def http_json(method, url, body=None, check_robots=True):
        calls.append(url)
        if url.endswith("R-1"):
            return 200, {"jobPostingInfo": {"startDate": "2026-12-15", "title": "SWE"}}, None
        return 404, None, "HTTP_ERROR"

    rows = [(1, "https://acme.wd5.myworkdayjobs.com/en-US/External/job/Pune/SWE_R-1", None, True),
            (2, "https://acme.wd5.myworkdayjobs.com/External/job/Pune/SWE_R-2", None, True)]
    _, saved = _run(monkeypatch, rows, http_json=http_json)
    assert calls[0] == "https://acme.wd5.myworkdayjobs.com/wday/cxs/acme/External/job/Pune/SWE_R-1"
    assert saved["open"] == [1] and saved["closed"] == [2]
    assert saved["dates"] == [("2026-12-15", 1)]


def test_unreadable_page_falls_back_to_relisted(monkeypatch):
    rows = [(1, "https://careers.acmecorp.in/job/1", _local(2), True),
            (2, "https://careers.acmecorp.in/job/2", None, True)]
    out, saved = _run(monkeypatch, rows, http_get=lambda url: (503, "", "HTTP_ERROR"))
    assert saved["open"] == [1] and out["unknown"] == 1


def _page_result(monkeypatch, html):
    rows = [(1, "https://careers.acmecorp.in/job/1", None, True)]
    _, saved = _run(monkeypatch, rows, http_get=lambda url: (200, html, None))
    return saved


@pytest.mark.parametrize("html", [
    # Dice, as served on 31 Dec 2026
    '<div><svg></svg>Sorry this job is no longer available. The Similar Jobs shown below might interest you.</div>',
    # SmartRecruiters: the closed page keeps its schema.org attributes
    '<main itemscope itemtype="http://schema.org/JobPosting"><button disabled>Sorry, this job has expired</button></main>',
    "<h2>This position has been filled.</h2>",
    "<p>We&#39;re sorry, the job posting has expired</p>",
    "<div>This job is no longer accepting applications</div>",
    "<p>\n  The position you are looking for is no longer open.\n</p>",
])
def test_page_that_says_the_job_is_closed_closes_it(monkeypatch, html):
    saved = _page_result(monkeypatch, f"<html><body><h1>Engineer</h1>{html}</body></html>")
    assert saved["closed"] == [1] and saved["open"] == []


@pytest.mark.parametrize("html", [
    '<script>var messages = {closed: "<p>This job is no longer available</p>"}</script>',
    '<template><p>This job is no longer available</p></template>',
    "<!-- <p>This job is no longer available</p> -->",
    '<div hidden><p>This job is no longer available</p></div>',
    '<div style="display: none"><p>This job is no longer available</p></div>',
    "<p>Applications are reviewed until this position has been filled.</p>",
    "<p>Once the job has expired, we keep your details for 6 months.</p>",
    "<p>If this job is no longer available, try our other roles.</p>",
    "<p>You will replace a system that is no longer available.</p>",
    # BrassRing: every message the page might need, before its script fills in the job
    "<p>This job is no longer available</p><button>{{settings.ApplyButtonText}}</button>",
    # Hidden by a stylesheet we can't see: the job's own markup says it is still advertised.
    '<script type="application/ld+json">{"@type": "JobPosting"}</script><p class="x1">This job is no longer available</p>',
])
def test_open_page_that_only_mentions_closing_stays_open(monkeypatch, html):
    saved = _page_result(monkeypatch, f"<html><body><h1>Engineer</h1>{html}<p>Apply now</p></body></html>")
    assert saved["open"] == [1] and saved["closed"] == []


def test_read_from_board_needs_the_board_as_source():
    from core.services.job_liveness import read_from_board
    gh = "https://job-boards.greenhouse.io/acme/jobs/123456"
    assert read_from_board(gh, "job-boards.greenhouse.io")
    assert read_from_board("https://jobs.ashbyhq.com/acme/0cb3d517-64fe-4f15-ae51-6917cf33fc55", "jobs.ashbyhq.com")
    assert not read_from_board(gh, "builtin.com")          # found through a search, not read on the board
    assert not read_from_board("https://careers.acmecorp.in/jobs/1", "careers.acmecorp.in")
    assert not read_from_board("", None)
