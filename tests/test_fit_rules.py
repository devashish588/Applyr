"""Rule-based fresher / India / role checks (PRD phase 2, R7)."""
from core.services.fit_rules import check, india_based, location_reason, min_years

PROFILE = {"job_preferences": {"target_roles": ["Software Engineer", "ML Engineer"], "experience_level": "entry",
                               "target_locations": ["Bengaluru", "Remote"]}}


def _job(title="Software Engineer", location="Bengaluru, India", jd="Build APIs."):
    return {"title": title, "location": location, "jd_text": jd}


def test_entry_level_india_job_passes():
    assert check(_job(), PROFILE) == []
    assert check(_job("Junior Software Engineer", "Remote"), PROFILE) == []


def test_role_level_and_experience():
    assert check(_job("Account Executive - Retail"), PROFILE) == ["Not one of your target roles"]
    assert "Senior role" in check(_job("Senior Software Engineer"), PROFILE)
    assert "Level II or above" in check(_job("Software Engineer II"), PROFILE)
    assert "Asks for 3+ years" in check(_job(jd="You have 3-5 years of professional experience."), PROFILE)
    assert min_years("Founded with 25 years of experience in retail") is None


def test_location_rules_for_india_based_user():
    assert location_reason("San Francisco, CA", "") == "Outside India (San Francisco, CA)"
    assert location_reason("Remote (United States)", "") == "Outside India (Remote (United States))"
    assert location_reason("Remote - Anywhere", "") is None
    assert location_reason("Gurugram, HR, IN", "") is None
    assert location_reason("Remote", "Candidates must be authorized to work in the United States.") == "Needs US work authorisation"


def test_india_from_resume_when_settings_are_template():
    template = {"personal": {"city": "Your City"}, "job_preferences": {"target_locations": ["San Francisco", "New York"]}}
    assert not india_based(template)
    assert india_based(template, {"parsed_json": {"location": "India (Remote)"}})
    # Not India-based: a US job is not flagged for location.
    us_user = {"job_preferences": {"target_roles": ["Software Engineer"], "target_locations": ["Austin"]}}
    assert check(_job(location="Austin, TX"), us_user) == []
