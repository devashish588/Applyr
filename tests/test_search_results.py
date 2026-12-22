"""No-AI reading of search results and job pages (PRD phase 2, R6). Company names are made up."""
from core.services.jobposting_ld import extract
from core.services.search_results import from_title, is_job_page, jobs_from_results


def test_naukri_title_with_dash_inside_role():
    url = "https://www.naukri.com/job-listings-software-engineer-full-stack-acmesoft-hyderabad-0-to-2-years-1"
    got = from_title(url, "Software Engineer - Full Stack - Hyderabad - Acmesoft Labs - 0 to 2 years of experience")
    assert got == {"title": "Software Engineer - Full Stack", "company": "Acmesoft Labs", "location": "Hyderabad",
                   "experience": "0 to 2 years of experience"}


def test_naukri_title_without_experience_or_wrong_company_is_skipped():
    url = "https://www.naukri.com/job-listings-ai-engineer-llm-acmesoft-bengaluru-2"
    assert from_title(url, "AI Engineer - LLM Applications - Acmesoft") is None
    assert from_title(url, "AI Engineer - Pune - Other Corp - 1 to 2 years of experience") is None


def test_other_site_title_formats():
    assert from_title("https://www.dice.com/job-detail/x", "Remote Software Engineer - Python/Go - Acme Inc. - Remote | Dice.com") == \
        {"title": "Remote Software Engineer - Python/Go", "company": "Acme Inc.", "location": "Remote", "experience": None}
    assert from_title("https://www.glassdoor.com/job-listing/jv?jl=1", "Acme hiring Python AI Engineer Job in Pune")["company"] == "Acme"
    got = from_title("https://www.foundit.in/job/x", "AI Engineer with 0 - 1 Years of Experience at Acme in Pune,India")
    assert got["company"] == "Acme" and got["experience"] == "0 - 1 Years of Experience"
    assert from_title("https://in.indeed.com/viewjob?jk=1", "AI Engineer - India - Indeed.com") is None  # no company
    assert from_title("https://www.foundit.in/job/x", "AI Engineer with 2 - 5 Years of Experience at Acme in Jaipur | Position Closed") is None
    assert from_title("https://www.foundit.in/job/x", "Python AI Engineer with 0 - 1 Years of Experience ...") is None


def test_only_single_job_pages_count():
    assert is_job_page("https://www.naukri.com/job-listings-ai-engineer-acme-pune-1")
    assert not is_job_page("https://www.naukri.com/ai-engineer-jobs-in-pune")
    assert is_job_page("https://in.indeed.com/viewjob?jk=4fa9da9612788474")
    assert not is_job_page("https://in.indeed.com/q-ai-engineer-jobs.html")


PAGE = """<html><script type="application/ld+json">{"@context":"https://schema.org","@type":"JobPosting",
"title":"Backend Engineer","hiringOrganization":{"@type":"Organization","name":"Acme"},
"datePosted":"2026-12-10","validThrough":"2027-01-31","employmentType":"FULL_TIME",
"jobLocation":{"@type":"Place","address":{"addressLocality":"Pune","addressCountry":"IN"}},
"description":"&lt;p&gt;Build APIs in Python.&lt;/p&gt;"}</script></html>"""


def test_jobposting_extract_and_expiry():
    job = extract(PAGE, "https://acme.example/jobs/1")[0]
    assert (job["title"], job["company"], job["location"], job["posted_at"]) == ("Backend Engineer", "Acme", "Pune, IN", "2026-12-10")
    assert job["jd_text"] == "Build APIs in Python."
    assert extract(PAGE.replace("2027-01-31", "2026-01-31"), "u") == []  # closed posting


def test_readable_page_without_data_is_left_to_ai():
    results = [{"url": "https://wellfound.com/jobs/123-backend", "title": "Backend - Acme - Remote"}]
    assert jobs_from_results(results, lambda u: (200, "<html>no data</html>", None)) == []
    assert jobs_from_results(results, lambda u: (200, PAGE, None))[0]["company"] == "Acme"
