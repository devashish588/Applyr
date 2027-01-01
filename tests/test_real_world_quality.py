"""Cases met when checking live data by hand on 1 January 2027: jobs, people and startups that should not have been shown."""
import pytest

from core.services.contacts import finder, mail_check
from core.services.contacts.people import heuristic_people, people_on_page, works_elsewhere
from core.services.fit_rules import check, location_reason
from core.services.funding_news import not_a_startup
from core.services.role_match import RoleMatcher

ME = {"personal": {"city": "Pune"}, "job_preferences": {"target_roles": ["AI Engineer", "Full Stack Developer"], "experience_level": "entry"}}


@pytest.mark.parametrize("place", ["Morocco", "Tangier, Morocco", "Costa Rica", "Taipei, Taiwan", "New Taipei", "Athens, Greece", "Córdoba", "Nepal"])
def test_jobs_abroad_are_turned_down(place):
    assert location_reason(place, "").startswith("Outside India")


@pytest.mark.parametrize("place", ["Trichy, India", "RJ, India", "Panchgani / Remote, India", "Noida, Uttar Pradesh", "Kerala", "Remote", "", "Hinjewadi",
                                   "Surat, Gujarat", "Indianapolis or Pune", "Worldwide"])
def test_jobs_in_india_or_anywhere_stay(place):
    assert location_reason(place, "") is None


@pytest.mark.parametrize("title", ["Enterprise Sales Specialist, Document AI", "Account Director - Agentic AI Enterprise Sales", "Product Management - AI Payments",
                                   "Junior AI Video Editor", "AI Recruiter"])
def test_another_profession_is_not_an_ai_engineer(title):
    assert "Not one of your target roles" in check({"title": title, "location": "Pune"}, ME)


@pytest.mark.parametrize("title", ["AI GTM Engineer (Internship)", "AI Intern", "Full Stack + AI Intern", "Software Engineer (AI)", "AI/ML Intern",
                                   "Internship- AI & Growth Engineering Intern - AI/ML & Marketing Operations Automation", "AI Engineer, HR Tech"])
def test_building_jobs_still_match(title):
    assert RoleMatcher.for_user(ME).matches(title)


def test_a_role_the_person_chose_always_matches():
    assert RoleMatcher.for_user({"job_preferences": {"target_roles": ["AI Product Manager", "Sales Executive"]}}).matches("Product Manager, AI")
    assert RoleMatcher.for_user({"job_preferences": {"target_roles": ["Sales Executive"]}}).matches("Inside Sales Executive")


def test_a_c_level_job_is_not_for_a_fresher():
    assert "Senior role" in check({"title": "CTO in AI", "location": "Pune"}, ME)


def test_a_quoted_customer_is_not_a_contact():
    page = "What clients say\n“They built a pipeline.”\nCTO\nQuant Trading Firm\nGreat team\nRomi Jensen\nCEO, Techify\n"
    assert people_on_page(page, "https://x.in", "DataSOS Technologies", llm=lambda *a: []) == []


def test_each_person_keeps_their_own_title():
    page = "Hardik Dave\nCEO\nRushabh Mamania\nCBO\nShubham Kanojia\nCTO\nNavin Kumar\nA line about him and his long story at the firm"
    assert [(p["name"], p["role"]) for p in heuristic_people(page, "u")] == [("Hardik Dave", "CEO"), ("Rushabh Mamania", "CBO"), ("Shubham Kanojia", "CTO")]


def test_advisers_and_template_people_are_left_out_even_when_the_ai_lists_them():
    page = "Anita Ramachandran\nLeading HR Committee, Founder SOLVEXUS, Advisor Mercer\nAbigail Paul\nSpecialties: CEO & Founder\nVishal Adsool\nFounder & CEO"
    ai = lambda *a: [{"name": "Anita Ramachandran", "role": "Leading HR Committee, Founder SOLVEXUS, Advisor Mercer"},
                     {"name": "Abigail Paul", "role": "Specialties: CEO & Founder"}, {"name": "Vishal Adsool", "role": "Founder & CEO"}]
    assert [p.name for p in people_on_page(page, "u", "Equations Work", llm=ai)] == ["Vishal Adsool"]


@pytest.mark.parametrize("role, company, elsewhere", [
    ("CEO, Techify", "Daksh Technology", True), ("Founder at Acme", "Acme Labs", False), ("Head of Engineering", "Acme", False), ("VP, Product", "Acme", False),
    ("Founder & CEO", "Acme", False), ("Co-Founder, Acme", "Acme", False), ("Talent Acquisition Manager", "Acme", False), ("Founder & Chief Executive Officer", "Acme", False),
    ("Founder and CTO at Globex", "Acme", True), ("Angel investor", "Acme", True)])
def test_works_elsewhere(role, company, elsewhere):
    assert works_elsewhere(role, company) is elsewhere


def test_a_server_that_may_not_ask_mail_servers_says_so_and_asks_only_once(monkeypatch):
    mail_check.clear_cache()
    tries = []

    def refuse(address, timeout):
        tries.append(address)
        raise OSError("blocked")
    monkeypatch.setattr(mail_check.socket, "create_connection", refuse)
    monkeypatch.setattr(mail_check, "mx_hosts", lambda d: ["mx." + d])
    for d in ("a.in", "b.in"):
        out = mail_check.check(d, [f"x@{d}"])
        assert out.results == {f"x@{d}": "unknown"} and not out.reachable
    assert len(tries) == 1
    assert "hiring inbox or LinkedIn" in finder._why_no_email("a.in", None, mail_check.check)
    mail_check.clear_cache()


@pytest.mark.parametrize("company, amount, big", [("LTN Compute (L&T)", "₹218.6 crore", True), ("Silfex India Mfg", "$1 billion", True), ("KleeNest", "$2.4 Mn", False),
                                                  ("Hocco", "Rs 460 Cr", False), ("Kello", None, False), ("Big", "Rs 1 lakh crore", True)])
def test_big_company_projects_are_not_startups(company, amount, big):
    assert not_a_startup(company, amount) is big
