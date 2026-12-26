"""Extraction parser parity: production search_adapter must share the canonical
_parse_json_safely behavior (no duplicate parser), with VALID_EMPTY /
PARSE_FAILURE / EMPTY_RESPONSE distinguished. No network calls."""
import inspect
import json
import os
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

os.environ.setdefault("TAVILY_API_KEY", "test-dummy")

from agents.web_research_agent import _parse_json_safely
from core.services import job_source_adapters as _adapters
from core.services.job_source_adapters import _looks_like_empty_json, search_adapter

JOB = ('{"title": "Backend Engineer", "company": "Acme", "location": "Remote", '
       '"url": "https://linkedin.com/jobs/1", "source": "linkedin", '
       '"type": "fulltime", "hr_email": null, '
       '"description_snippet": "Build APIs", "required_skills": ["Python"]}')
JOB2 = JOB.replace("Backend Engineer", "Data Analyst").replace("/jobs/1", "/jobs/2")

FIXTURES = {
    "valid_array": (f"[{JOB},{JOB2}]", 2),
    "object_wrap": ('{"jobs": [' + JOB + "," + JOB2 + "]}", 2),
    "fenced": ("```json\n[" + JOB + "," + JOB2 + "]\n```", 2),
    "prose_wrap": (("Here are the job postings I found:\n[" + JOB + "," + JOB2 +
                    "]\nLet me know if you want more details."), 2),
    "truncated": ("[" + JOB + ",\n" + '{"title": "Data Analyst", "company": "Incomp', 1),
    "empty_array": ("[]", 0),
    "prose_only": (("I could not find any actual job postings in these results. "
                    "The pages appear to be category listings."), 0),
    "python_repr": (("[{'title': 'Backend Engineer', 'company': 'Acme', "
                     "'location': 'Remote', 'url': 'https://linkedin.com/jobs/1', "
                     "'source': 'linkedin', 'type': 'fulltime', 'hr_email': None, "
                     "'description_snippet': 'Build APIs', "
                     "'required_skills': ['Python']}]"), 0),
}

TAVILY_10 = [{"url": f"https://linkedin.com/jobs/{i}", "title": f"Job {i}",
              "content": "x" * 200} for i in range(10)]
SRC = SimpleNamespace(host="linkedin.com")
PROF = {"job_preferences": {"target_roles": ["Software Engineer"],
                            "target_locations": ["Remote"]},
        "skills": {"languages": ["Python"], "frameworks": [], "tools": []}}
RESUME = {"roles_json": ["Software Engineer"], "skills_json": ["Python"]}
PA = [{"provider": "groq", "attempts": 1, "final_category": "SUCCESS"}]


def _run_adapter(raw_text):
    mock_resp = MagicMock()
    mock_resp.content = raw_text
    mock_resp.provider_attempts = list(PA)
    mock_llm = MagicMock()
    mock_llm.invoke.return_value = mock_resp
    with patch("agents.web_research_agent._run_tavily", return_value=TAVILY_10):
        with patch("utils.llm_client.get_llm", return_value=mock_llm):
            return search_adapter(SRC, PROF, RESUME)


# -- canonical parser: exact accepted behavior --
def test_parser_valid_array():
    assert len(_parse_json_safely(FIXTURES["valid_array"][0])) == 2


def test_parser_object_wrap():
    assert len(_parse_json_safely(FIXTURES["object_wrap"][0])) == 2


def test_parser_fenced():
    assert len(_parse_json_safely(FIXTURES["fenced"][0])) == 2


def test_parser_prose_wrap():
    assert len(_parse_json_safely(FIXTURES["prose_wrap"][0])) == 2


def test_parser_truncated_recovers():
    # CRITICAL: truncated output must salvage the completed job object
    assert len(_parse_json_safely(FIXTURES["truncated"][0])) == 1


def test_parser_empty_array():
    assert _parse_json_safely(FIXTURES["empty_array"][0]) == []


def test_parser_prose_only():
    assert _parse_json_safely(FIXTURES["prose_only"][0]) == []


def test_parser_python_repr_rejected():
    # Canonical contract has no Python-repr support
    assert _parse_json_safely(FIXTURES["python_repr"][0]) == []


# -- production uses the single shared implementation --
def test_no_duplicate_parser_in_production():
    src = inspect.getsource(_adapters.search_adapter)
    assert "_parse_json_safely" in src
    assert "_local_parse" not in src


# -- adapter integration --
def test_adapter_valid_response_success():
    jobs, cat, err, raw, pa = _run_adapter(FIXTURES["valid_array"][0])
    assert cat == "SUCCESS" and len(jobs) == 2 and raw == 10


def test_adapter_valid_empty_no_results():
    jobs, cat, err, raw, pa = _run_adapter(FIXTURES["empty_array"][0])
    assert cat == "NO_RESULTS" and len(jobs) == 0


def test_adapter_truncated_recovers_success():
    jobs, cat, err, raw, pa = _run_adapter(FIXTURES["truncated"][0])
    assert cat == "SUCCESS" and len(jobs) == 1


def test_adapter_malformed_parser_error():
    jobs, cat, err, raw, pa = _run_adapter(FIXTURES["prose_only"][0])
    assert cat == "PARSER_ERROR" and len(jobs) == 0


def test_adapter_blank_empty_response():
    jobs, cat, err, raw, pa = _run_adapter("")
    assert cat == "PROVIDER_ERROR" and len(jobs) == 0


def test_adapter_provider_attempts_preserved():
    jobs, cat, err, raw, pa = _run_adapter(FIXTURES["valid_array"][0])
    assert pa == PA


# -- differential parity across all eight fixtures --
def test_production_matches_canonical_counts():
    for name, (text, expected) in FIXTURES.items():
        assert len(_parse_json_safely(text)) == expected, name
        jobs, cat, err, raw, pa = _run_adapter(text)
        assert len(jobs) == expected, name


# -- grounding: the model may only point at pages the search returned --
def test_model_listing_with_invented_url_is_dropped():
    raw = json.dumps([
        {"title": "Backend Engineer", "company": "Acme", "url": "https://linkedin.com/jobs/3/",
         "location": "Remote", "description_snippet": "model summary", "required_skills": ["Python", "Rust"]},
        {"title": "Made Up Role", "company": "Ghost", "url": "https://linkedin.com/jobs/999",
         "location": "Remote", "description_snippet": "invented", "required_skills": []},
    ])
    jobs, cat, err, provider_raw, _ = _run_adapter(raw)
    assert cat == "SUCCESS" and provider_raw == 10
    assert [j["url"] for j in jobs] == ["https://linkedin.com/jobs/3"]  # the search result's own URL
    job = jobs[0]
    # stored text is the search result's snippet, not the model's summary
    assert job["jd_text"].startswith("Job 3") and "model summary" not in job["jd_text"]
    # skills and location the snippet doesn't contain are not kept
    assert job["required_skills"] == []
    assert job["location"] == ""


def test_model_listings_matching_no_result_return_no_results():
    raw = json.dumps([{"title": "Ghost", "company": "G", "url": "https://example.com/x",
                       "description_snippet": "", "required_skills": []}])
    jobs, cat, err, _, _ = _run_adapter(raw)
    assert jobs == [] and cat == "NO_RESULTS"
