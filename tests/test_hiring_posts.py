"""India hiring posts and walk-ins (PRD R10): rules only, no AI, no network."""
from datetime import date, datetime, timezone

from core.services.hiring_posts import judge, post_url, read_dates, read_post, to_job
from core.services.job_trust import score

TODAY = date(2026, 12, 22)
YES = lambda d: True   # every domain resolves
NO = lambda d: False

WALK_IN = """Acme Software is hiring! Walk-in drive for freshers
Role: Associate Software Engineer
Walk-in date: 27th - 29th December 2026, 10 AM to 1 PM
Venue: Acme Software, 4th Floor, Tower B, Magarpatta City, Pune
Eligibility: B.E/B.Tech 2025 and 2026 batch
Carry your resume. Contact: careers@acmesoft.in"""


def test_reads_a_walk_in():
    p = read_post(WALK_IN, TODAY)
    assert p.kind == "walk_in"
    assert p.company == "Acme Software"
    assert p.role == "Associate Software Engineer"
    assert p.venue.startswith("Acme Software, 4th Floor") and "Pune" in p.venue
    assert p.dates == ["2026-12-27", "2026-12-29"]  # a range gives its first and last day
    assert p.emails == ["careers@acmesoft.in"]
    ok, why = judge(p, resolves=YES, today=TODAY)
    assert ok and why[0] == "Company site found: acmesoft.in"
    job = to_job(p, WALK_IN, now=datetime(2026, 12, 22, 10))
    assert job["source"] == "walk_in" and "walk-in 2026-12-27 to 2026-12-29" in job["title"]
    assert job["url"] == post_url(WALK_IN) and job["url"].startswith("post-")


def test_walk_in_needs_company_venue_and_date():
    p = read_post("Walk-in interview tomorrow for developers. Call 9876543210", TODAY)
    ok, why = judge(p, resolves=YES, today=TODAY)
    assert not ok and why[0].startswith("Missing the company and the venue and the walk-in date")


def test_fee_posts_are_dropped():
    p = read_post(WALK_IN + "\nRegistration fee of Rs 500 to be paid at the venue.", TODAY)
    assert judge(p, resolves=YES, today=TODAY) == (False, ["Asks the candidate to pay a fee"])
    p = read_post(WALK_IN + "\nPay ₹2000 for the training kit.", TODAY)
    assert not judge(p, resolves=YES, today=TODAY)[0]


def test_company_must_be_real():
    p = read_post("Zyx Labs is hiring Java developers. Mail resume to zyxlabs.hr@gmail.com", TODAY)
    ok, why = judge(p, resolves=YES, today=TODAY)
    assert not ok and why[0].startswith("No company website or company email in the post")
    ok, why = judge(p, link="https://zyxlabs.io/careers", resolves=YES, today=TODAY)
    assert ok and "Contact is a personal email or phone, not a company address" in why
    assert not judge(read_post(WALK_IN, TODAY), resolves=NO, today=TODAY)[0]


def test_past_walk_in_is_dropped_and_scored_out():
    old = WALK_IN.replace("27th - 29th December 2026", "10th December 2026")
    assert judge(read_post(old, TODAY), resolves=YES, today=TODAY) == (False, ["The walk-in date has passed"])
    job = {"title": "x", "source": "walk_in", "url": "post-abc", "jd_text": WALK_IN, "posted_at": "2026-12-22"}
    assert score(job, now=datetime(2026, 12, 23, tzinfo=timezone.utc))[0] >= 50
    assert "Walk-in until 29 Dec 2026" in score(job, now=datetime(2026, 12, 23, tzinfo=timezone.utc))[1]
    assert score(job, now=datetime(2026, 12, 30, 12, tzinfo=timezone.utc)) == (0, ["The walk-in date has passed"])


def test_post_without_line_breaks():
    flat = ("Bright Infotech is hiring! Walk-in drive for freshers. Role: Junior Developer. Walk-in date: 28th "
            "December 2026. Venue: Bright Infotech Pvt. Ltd., Baner Road, Pune. Carry two photos. Mail hr@brightinfotech.in")
    p = read_post(flat, TODAY)
    assert (p.company, p.role, p.dates) == ("Bright Infotech", "Junior Developer", ["2026-12-28"])
    assert p.venue == "Bright Infotech Pvt. Ltd., Baner Road, Pune"


def test_date_formats():
    got = read_dates("on 24/12/2026, Dec 26, 2026 and 3rd Jan", TODAY)
    assert got == [date(2026, 12, 24), date(2026, 12, 26), date(2027, 1, 3)]
