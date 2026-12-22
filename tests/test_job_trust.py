"""Real-job score and liveness URL parsing (PRD phase 1)."""
from datetime import datetime, timedelta, timezone

from core.services.job_liveness import _board_of
from core.services.job_trust import HIDE_BELOW, score

NOW = datetime(2026, 12, 22, 12, 0, tzinfo=timezone.utc)


def _ago(days):
    return (NOW - timedelta(days=days)).replace(tzinfo=None).isoformat()


def _job(**kw):
    base = {"title": "Software Engineer", "company": "Acme", "url": "https://jobs.lever.co/acme/" + "a" * 36,
            "source": "jobs.lever.co", "jd_text": "Build APIs in Python.", "posted_at": _ago(3), "scraped_at": _ago(1)}
    return {**base, **kw}


def test_fresh_job_on_company_board_scores_full():
    pts, why = score(_job(), now=NOW)
    assert pts == 100
    assert "On the company's own job board" in why and "Posted 3 days ago" in why


def test_closed_job_scores_zero():
    pts, why = score(_job(closed_at=_ago(0)), now=NOW)
    assert pts == 0 and why == ["No longer on the company's job board"]


def test_old_and_undated_jobs_are_hidden():
    assert score(_job(posted_at=_ago(60)), now=NOW)[0] < HIDE_BELOW
    pts, why = score(_job(posted_at=None, scraped_at=_ago(40)), now=NOW)
    assert pts < HIDE_BELOW and "Posting date unknown; first seen 40 days ago" in why


def test_undated_but_recent_job_stays_visible():
    pts, _ = score(_job(posted_at=None, scraped_at=_ago(2)), now=NOW)
    assert pts >= HIDE_BELOW


def test_fee_and_talent_pool_listings():
    assert score(_job(jd_text="A registration fee of Rs 2000 is required."), now=NOW)[0] < HIDE_BELOW
    pts, why = score(_job(title="Join our talent pool"), now=NOW)
    assert pts < HIDE_BELOW and "Talent-pool or always-open listing" in why


def test_reposts_and_aggregator_copies_lose_points():
    pts, why = score(_job(), repost_count=3, now=NOW)
    assert pts == 70 and "Posted 4 times by this company" in why
    pts, _ = score(_job(url="https://www.indeed.com/viewjob?jk=1"), now=NOW)
    assert pts == 90


def test_board_of_reads_ats_urls():
    assert _board_of("https://job-boards.greenhouse.io/stripe/jobs/7012345") == (0, "stripe", "7012345")
    uid = "0f1e2d3c-4b5a-6978-8a9b-0c1d2e3f4a5b"
    assert _board_of(f"https://jobs.lever.co/Acme/{uid}") == (1, "acme", uid)
    assert _board_of(f"https://jobs.ashbyhq.com/openai/{uid}?src=x") == (2, "openai", uid)
    assert _board_of("https://www.ycombinator.com/companies/x/jobs/abc") is None


def test_date_posted_read_from_job_page_markup():
    from core.services.job_liveness import DATE_POSTED
    html = '<script type="application/ld+json">{"@type":"JobPosting","datePosted": "2026-12-02T00:26:42Z"}</script>'
    assert DATE_POSTED.search(html).group(1)[:19] == "2026-12-02T00:26:42"
