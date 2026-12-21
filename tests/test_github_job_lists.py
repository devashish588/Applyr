"""GitHub job lists adapter + Discover filter clauses (offline)."""
from datetime import datetime
from types import SimpleNamespace

import pytest

from core.services import github_job_lists as gl
from core.services import job_filters as jf
from core.services.job_source_adapters import _mode_to_adapter, dispatch
from core.services.job_source_service import _classify_url, _policy_for_host

TODAY = datetime(2026, 12, 21, 12, 0)

HTML_LIST = """
<table><thead><tr><th>Company</th><th>Role</th><th>Location</th><th>Application</th><th>Age</th></tr></thead>
<tbody>
<tr><td><strong><a href="https://simplify.jobs/c/Acme">Acme</a></strong></td><td>AI Engineer, New Grad</td>
<td>Austin, TX</td><td><a href="https://jobs.lever.co/acme/123"><img alt="Apply"></a> <a href="https://simplify.jobs/p/1">S</a></td><td>2d</td></tr>
<tr><td>\u21b3</td><td>Backend Engineer</td><td>Remote</td><td><a href="https://jobs.lever.co/acme/456">Apply</a></td><td>0d</td></tr>
<tr><td>Closed Co</td><td>ML Engineer</td><td>NYC</td><td>\U0001F512</td><td>1d</td></tr>
<tr><td>Old Co</td><td>AI Researcher</td><td>Boston, MA</td><td><a href="https://old.example/9">Apply</a></td><td>2mo</td></tr>
</tbody></table>
"""

MD_LIST = """
| Company | Role | Location | Application/Link | Date Posted |
| ------- | ---- | -------- | ---------------- | ----------- |
| **[Globex](https://globex.example)** | Software Engineer Intern | Pune<br>Remote | <a href="https://globex.example/jobs/1"><img alt="Apply"></a> | Dec 20 |
| \u21b3 | Data Science Intern | <details><summary>**2 locations**</summary>Hyderabad</br>Delhi</details> | <a href="https://globex.example/jobs/2">Apply</a> | Dec 15 |
| Nolink Inc | QA Intern | Remote | \U0001F512 | Dec 19 |
"""


def test_days_ago_formats():
    assert gl.days_ago("0d", TODAY) == 0
    assert gl.days_ago("2w", TODAY) == 14
    assert gl.days_ago("3mo", TODAY) == 90
    assert gl.days_ago("5h", TODAY) == 0
    assert gl.days_ago("Dec 20", TODAY) == 1
    assert gl.days_ago("2026-12-01", TODAY) == 20
    assert gl.days_ago("Dec 30", datetime(2027, 1, 2)) == 3  # last year's December
    assert gl.days_ago("soon", TODAY) is None and gl.days_ago("", TODAY) is None


def test_parse_html_table_carries_company_and_skips_closed():
    rows = gl.parse_list(HTML_LIST)
    assert [(r["company"], r["role"], r["link"]) for r in rows] == [
        ("Acme", "AI Engineer, New Grad", "https://jobs.lever.co/acme/123"),
        ("Acme", "Backend Engineer", "https://jobs.lever.co/acme/456"),
        ("Old Co", "AI Researcher", "https://old.example/9"),
    ]


def test_parse_markdown_table():
    rows = gl.parse_list(MD_LIST)
    assert [(r["company"], r["role"]) for r in rows] == [
        ("Globex", "Software Engineer Intern"), ("Globex", "Data Science Intern")]
    assert rows[0]["location"] == "Pune, Remote"
    assert rows[1]["location"] == "Hyderabad, Delhi"
    assert rows[0]["link"] == "https://globex.example/jobs/1"


def test_role_keywords_drop_generic_words():
    prof = {"job_preferences": {"target_roles": ["AI Engineer", {"role": "Senior Backend Developer"}]}}
    assert gl.role_keywords(prof) == ["ai", "backend"]
    assert gl.role_keywords(None) == []


def test_select_rows_fresh_matching_newest_first():
    rows = gl.parse_list(HTML_LIST)
    picked = gl.select_rows(rows, ["ai", "backend"], max_jobs=10, max_age=14, today=TODAY)
    assert [r["role"] for r in picked] == ["Backend Engineer", "AI Engineer, New Grad"]  # 2mo-old dropped
    assert gl.select_rows(rows, ["quantum"], today=TODAY) == []
    assert len(gl.select_rows(rows, [], max_jobs=1, today=TODAY)) == 1


def test_fetch_jobs_builds_typed_jobs_with_posted_date(monkeypatch):
    url = "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/README.md"
    src = SimpleNamespace(url=url, name="x", host="raw.githubusercontent.com")
    monkeypatch.setattr(gl, "datetime", type("D", (datetime,), {"now": staticmethod(lambda: TODAY)}))
    jobs, cat, err, raw = gl.fetch_jobs(src, {"job_preferences": {"target_roles": ["AI Engineer"]}},
                                        lambda u: (200, HTML_LIST, None))
    assert cat == "SUCCESS" and err is None and raw == 3
    assert len(jobs) == 1
    j = jobs[0]
    assert (j["title"], j["company"], j["type"], j["url"]) == (
        "AI Engineer, New Grad", "Acme", "newgrad", "https://jobs.lever.co/acme/123")
    assert j["posted_at"] == "2026-12-19T12:00:00"


def test_fetch_jobs_error_and_empty(monkeypatch):
    src = SimpleNamespace(url="https://raw.githubusercontent.com/x/y/main/README.md", name="x", host="raw.githubusercontent.com")
    assert gl.fetch_jobs(src, None, lambda u: (404, "", "HTTP_ERROR"))[1] == "HTTP_ERROR"
    assert gl.fetch_jobs(src, None, lambda u: (200, "no tables here", None))[1] == "SCHEMA_CHANGED"


def test_github_list_routing():
    url = "https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/README.md"
    assert _classify_url(url) == ("github_list", "GitHubListAdapter")
    assert _policy_for_host("raw.githubusercontent.com", "github_list") == ("FEED", "GITHUB_LIST", True, False)
    assert _mode_to_adapter("GITHUB_LIST") == "GitHubListAdapter"


def test_dispatch_reaches_github_adapter(monkeypatch):
    from core.services import job_source_adapters as ja
    monkeypatch.setattr(ja, "_http_get", lambda u: (200, MD_LIST, None))
    src = SimpleNamespace(url="https://raw.githubusercontent.com/vanshb03/Summer2027-Internships/dev/README.md",
                          name="v", host="raw.githubusercontent.com", adapter="GitHubListAdapter", source_type="github_list")
    jobs, cat, *_ = dispatch(src, None, None)
    assert cat in ("SUCCESS", "NO_RESULTS")  # depends on today's date vs "Dec 20"


# ── Filters ───────────────────────────────────────────────────────────────────
def test_filter_clauses_whitelisted():
    out, params = jf.clauses(job_type="internship", posted_within="7", location="india",
                             category="data_ai", big_tech=True, date_col="scraped_at", now=TODAY)
    assert len(out) == 5 and params == ["2026-12-14T12:00:00"]
    assert "scraped_at >= %s" in out
    assert jf.clauses(job_type="ceo'; DROP TABLE jobs;--", posted_within="9999", location="mars",
                      category="nope") == ([], [])


def test_filter_sql_has_no_stray_placeholders():
    for sql in list(jf.JOB_TYPES.values()) + list(jf.LOCATIONS.values()) + list(jf.CATEGORIES.values()) + [jf.BIG_TECH]:
        assert "%" not in sql


@pytest.mark.parametrize("sort,expected", [
    (None, "COALESCE(posted_at, scraped_at) DESC NULLS LAST, id DESC"),
    ("oldest", "COALESCE(posted_at, scraped_at) ASC NULLS LAST, id ASC"),
    ("company_az", "lower(company) ASC, id DESC"),
    ("company_za", "lower(company) DESC, id DESC"),
    ("bogus", "COALESCE(posted_at, scraped_at) DESC NULLS LAST, id DESC"),
])
def test_order_by(sort, expected):
    assert jf.order_by(sort, "COALESCE(posted_at, scraped_at)") == expected


def test_resume_and_preference_roles_are_combined():
    prof = {"job_preferences": {"target_roles": ["Backend Engineer"]}}
    assert gl.role_keywords(prof, {"roles_json": ["data scientist", "software engineer"]}) == ["backend", "data", "scien", "software"]
    assert gl.role_keywords(prof, {}) == ["backend"]


def test_fulltime_only_skips_internship_lists():
    src = SimpleNamespace(url="https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/dev/README.md",
                          name="x", host="raw.githubusercontent.com")
    called = []
    jobs, cat, err, raw = gl.fetch_jobs(src, {"job_preferences": {"fulltime_only": True}},
                                        lambda u: called.append(u) or (200, HTML_LIST, None))
    assert (jobs, cat, called) == ([], "FILTERED", []) and "full-time" in err
    newgrad = SimpleNamespace(url="https://raw.githubusercontent.com/SimplifyJobs/New-Grad-Positions/dev/README.md",
                              name="x", host="raw.githubusercontent.com")
    assert gl.fetch_jobs(newgrad, {"job_preferences": {"fulltime_only": True}}, lambda u: (200, HTML_LIST, None))[1] != "FILTERED"


def test_clean_text_keeps_accents_drops_emoji():
    assert gl.clean_text("Zürich, Switzerland 🇨🇭 🔒") == "Zürich, Switzerland"
    assert gl.clean_text("São Paulo – Remote 🛂") == "São Paulo – Remote"


def test_speedyapply_ai_html_company_and_salary_row():
    md = ('| Company | Position | Location | Salary | Posting | Age |\n|---|---|---|---|---|---|\n'
          '| <a href="https://www.nvidia.com"><strong>NVIDIA</strong></a> | AI Compiler Intern | Zürich, Switzerland | $40/hr | '
          '<a href="https://nvidia.wd5.myworkdayjobs.com/job/1"><img alt="Apply"></a> | 2d |\n')
    rows = gl.parse_list(md)
    assert [(r["company"], r["role"], r["location"], r["link"]) for r in rows] == [
        ("NVIDIA", "AI Compiler Intern", "Zürich, Switzerland", "https://nvidia.wd5.myworkdayjobs.com/job/1")]
