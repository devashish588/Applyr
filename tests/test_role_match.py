"""Whole-role title matching."""
from core.services.role_match import RoleMatcher, role_names, tokens

PROFILE = {"job_preferences": {"target_roles": ["ML Engineer", "Backend Engineer"]}}
RESUME = {"roles_json": ["data analyst", "data scientist", "full stack engineer", "software engineer"]}


def m(title):
    return RoleMatcher.for_user(PROFILE, RESUME).matches(title)


def test_every_word_of_a_role_is_needed():
    assert m("Data Analyst - Finance")
    assert not m("Data Center Mechanical Engineer")
    assert not m("Financial Analyst - Lending")
    assert not m("Account Executive")


def test_spelling_variants_meet():
    assert m("Machine Learning Engineer I") and m("Sr. ML Engineer")
    assert m("Back-End Developer") and m("Full-Stack Engineer") and m("Fullstack Developer")
    assert m("SDE II, Payments") and m("Data Science Intern") and m("Data Analytics Associate")


def test_roles_from_resume_and_preferences_dedup():
    assert role_names(PROFILE, {"roles_json": ["ml engineer", "Data Scientist"]}) == ["ML Engineer", "Backend Engineer", "Data Scientist"]
    assert tokens("Gen-AI / LLM Engineer") >= {"ai", "generative", "llm"}


def test_no_roles_means_no_filter():
    assert RoleMatcher.for_user({}, {}).matches("Anything at all")
    assert not RoleMatcher.for_user({}, {})
