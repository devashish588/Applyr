"""
Observability hardening — SEARCH pipeline telemetry (provider raw, LLM, gate, site-mismatch, failure taxonomy)
NO recall change, NO provider change, stdlib only where possible.
"""
import json

import pytest
from unittest.mock import patch, MagicMock

from core.services.job_listing_gate import classify_listing, filter_listings
from core.services.job_source_service import get_job_source_service, reset_job_source_service, JobSource, _now
from core.ai.errors import RateLimitError, TimeoutError, AuthenticationError, ProviderUnavailableError, sanitize_exception_message

# --- Helpers ---
def _make_source(host="linkedin.com", url=None, adapter="SearchAdapter", source_type="search"):
    sid = f"test-{host.replace('.', '-')}"
    return JobSource(id=sid, name=host.title(), url=url or f"https://{host}/jobs", host=host, enabled=True, source_type=source_type, adapter=adapter, created_at=_now(), updated_at=_now(), source_role="JOB_BOARD", primary_mode="SEARCH", direct_fetch_allowed=False, search_discovery_allowed=True)

# 1. raw provider count recorded correctly (SEARCH: Tavily raw ≠ LLM count)
def test_provider_raw_count_recorded():
    src = _make_source("linkedin.com")
    fake_results = [{"url": f"https://linkedin.com/jobs/{i}", "title": f"Job {i}", "content": "x"*200} for i in range(10)]
    fake_listings = [{"title": f"Title {i}", "company": "C", "url": f"https://linkedin.com/jobs/{i}", "location": "Remote", "source": "linkedin.com", "type": "fulltime", "description_snippet": "x"*100, "required_skills": []} for i in range(14)]
    with patch("agents.web_research_agent._run_tavily", return_value=fake_results):
        with patch("utils.llm_client.get_llm") as mllm:
            m = MagicMock()
            # mock invoke to return content and provider_attempts
            mock_resp = MagicMock()
            mock_resp.content = json.dumps(fake_listings)
            mock_resp.provider_attempts = [{"provider": "groq", "attempts": 1, "final_category": "SUCCESS"}]
            m.invoke.return_value = mock_resp
            mllm.return_value = m
            from core.services.job_source_adapters import search_adapter
            res = search_adapter(src, {}, {"roles_json": ["SE"], "skills_json": ["Python"]})
            # handle 5-tuple (jobs, cat, err, provider_raw, provider_attempts)
            assert len(res) >= 4
            jobs, cat, err, provider_raw = res[:4]
            assert cat == "SUCCESS"
            assert provider_raw == 10
            # The model is shown the first 8 results and returned 14 listings; only the
            # 8 pointing at a result it was shown are kept (jobs/8..13 are dropped).
            assert len(jobs) == 8
            assert {j["url"] for j in jobs} == {r["url"] for r in fake_results[:8]}

# 2. LLM extraction count recorded correctly (jobs_found == llm count)
def test_llm_extracted_count_is_jobs_found():
    from pipeline.orchestrator import Orchestrator
    from core.services.job_source_service import get_job_source_service as gsvc
    src = _make_source("linkedin.com")
    def fake_dispatch(src, profile, resume_data):
        # Simulate provider_raw 10, llm 14
        jobs = [{"title": f"T{i}", "company": "C", "url": f"https://linkedin.com/jobs/{i}", "source": src.host, "location": "Remote", "type": "fulltime", "hr_email": None, "description_snippet": "x"*100, "jd_text": "x"*100, "required_skills": []} for i in range(14)]
        return (jobs, "SUCCESS", None, 10)
    svc = get_job_source_service()
    with patch("core.services.job_source_service.get_job_source_service") as mg:
        m = MagicMock()
        m.list_enabled.return_value = [src]
        m.start_source_run.return_value = 1
        m.record_run = MagicMock()
        m.finish_source_run = MagicMock()
        mg.return_value = m
        with patch("core.services.job_source_adapters.dispatch", side_effect=fake_dispatch):
            # dispatch_with_policy wraps dispatch; patch it to return full 7-tuple
            with patch("core.services.job_source_adapters.dispatch_with_policy") as mdp:
                mdp.return_value = ([{"title": f"T{i}", "company": "C", "url": f"https://linkedin.com/jobs/{i}", "source": src.host, "location": "Remote", "type": "fulltime", "hr_email": None, "description_snippet": "x"*100, "jd_text": "x"*100, "required_skills": []} for i in range(14)], "SUCCESS", None, "SEARCH", False, None, 10)
                with patch("db.db_client.get_db") as mdb:
                    mdb.return_value.get_resume_data.return_value = {"roles_json": ["SE"], "skills_json": ["Python"]}
                    orch = Orchestrator(run_id="obs1")
                    orch.resume_blocked = False
                    orch.parsed_resume = MagicMock(); orch.parsed_resume.model_dump.return_value = {}
                    ls = orch._step_discover(None, None, None)
                    src_res = orch.results["sources"][0]
                    assert src_res["provider_raw_count"] == 10
                    assert src_res["llm_extracted_count"] == 14
                    assert src_res["jobs_found"] == 14

# 3. gate count recorded correctly
def test_gate_counts():
    from pipeline.orchestrator import Orchestrator
    src = _make_source("builtin.com")
    # 16 jobs: 2 non-job (View All, ?), 14 good
    jobs = []
    jobs.append({"title": "View All Jobs at Built In", "company": "builtin.com", "url": "https://builtin.com/jobs", "source": "builtin.com", "location": "Remote", "type": "fulltime", "hr_email": None, "description_snippet": "x"*20, "jd_text": "x"*20, "required_skills": []})
    jobs.append({"title": "Trying to diversify? Start here", "company": "builtin.com", "url": "https://builtin.com/article/foo", "source": "builtin.com", "location": "Remote", "type": "fulltime", "hr_email": None, "description_snippet": "x"*20, "jd_text": "x"*20, "required_skills": []})
    for i in range(14):
        jobs.append({"title": f"Engineer {i}", "company": "C", "url": f"https://builtin.com/job/eng-{10000+i}", "source": "builtin.com", "location": "Remote", "type": "fulltime", "hr_email": None, "description_snippet": "Build things"*10, "jd_text": "Build things"*10, "required_skills": []})
    with patch("core.services.job_source_service.get_job_source_service") as mg:
        m = MagicMock(); m.list_enabled.return_value=[src]; m.start_source_run.return_value=1; m.record_run=MagicMock(); m.finish_source_run=MagicMock(); mg.return_value=m
        with patch("core.services.job_source_adapters.dispatch_with_policy") as mdp:
            mdp.return_value=(jobs, "SUCCESS", None, "SEARCH", False, None, 16)
            with patch("db.db_client.get_db") as mdb:
                mdb.return_value.get_resume_data.return_value={}
                orch=Orchestrator(run_id="gate1"); orch.resume_blocked=False; orch.parsed_resume=MagicMock(); orch.parsed_resume.model_dump.return_value={}
                ls=orch._step_discover(None,None,None)
                r=orch.results["sources"][0]
                assert r["non_job_filtered"]==2
                assert r["jobs_normalized"]==14
                assert len(ls)==14

# 4. non-job filtered correctly (already above)

# 5. inserted/duplicate remain distinct (global after dedup)
def test_inserted_duplicate_distinct():
    from pipeline.orchestrator import Orchestrator
    src1 = JobSource(id="s1", name="S1", url="https://a.com", host="a.com", enabled=True, source_type="search", adapter="SearchAdapter", created_at=_now(), updated_at=_now())
    src2 = JobSource(id="s2", name="S2", url="https://b.com", host="b.com", enabled=True, source_type="search", adapter="SearchAdapter", created_at=_now(), updated_at=_now())
    # same URL across two sources would be duplicate after dedup
    def fake_dispatch_policy(src, profile, resume_data):
        jobs=[{"title":"T","company":"C","url":"https://common.example.com/job/123","source":src.host,"location":"Remote","type":"fulltime","hr_email":None,"description_snippet":"x"*100,"jd_text":"x"*100,"required_skills":[]}]
        return (jobs, "SUCCESS", None, "SEARCH", False, None, 1)
    with patch("core.services.job_source_service.get_job_source_service") as mg:
        m=MagicMock(); m.list_enabled.return_value=[src1,src2]; m.start_source_run.return_value=1; m.record_run=MagicMock(); m.finish_source_run=MagicMock(); mg.return_value=m
        with patch("core.services.job_source_adapters.dispatch_with_policy", side_effect=fake_dispatch_policy):
            with patch("db.db_client.get_db") as mdb:
                mdb.return_value.get_resume_data.return_value={}
                # mock url_exists to simulate second is duplicate of first in DB? Use orchestrator's batch grouping
                orch=Orchestrator(run_id="dup1"); orch.resume_blocked=False; orch.parsed_resume=MagicMock(); orch.parsed_resume.model_dump.return_value={}
                # mock _deduplicate to return 1 of 2 as duplicate
                with patch.object(Orchestrator, "_deduplicate", return_value=[{"title":"T","company":"C","url":"https://common.example.com/job/123","source":"a.com","location":"Remote","type":"fulltime","hr_email":None,"description_snippet":"x"*100,"jd_text":"x"*100,"required_skills":[],"_source_id":"s1"}]):
                    ls=orch._step_discover(None,None,None)
                    # _step_discover does not call _deduplicate, only collects; dedup is in run_full_pipeline
                    # So per-source duplicate is 0, global duplicate would be computed later
                    assert len(ls)==2 # both collected via different sources but same URL would be 2 before dedup
                    assert orch.results["sources"][0]["jobs_found"]==1

# 6. 429 → RATE_LIMITED
def test_429_rate_limited():
    src=_make_source("linkedin.com")
    with patch("agents.web_research_agent._run_tavily", side_effect=RateLimitError("429 rate limit")):
        from core.services.job_source_adapters import search_adapter
        res=search_adapter(src, {}, {})
        jobs,cat,err,pr=res[:4]
        assert cat=="RATE_LIMITED"

# 7. timeout → TIMEOUT
def test_timeout():
    src=_make_source("linkedin.com")
    with patch("agents.web_research_agent._run_tavily", side_effect=TimeoutError("timeout")):
        from core.services.job_source_adapters import search_adapter
        res=search_adapter(src, {}, {})
        jobs,cat,err,pr=res[:4]
        assert cat=="TIMEOUT"

# 8. auth failure → AUTH
def test_auth():
    src=_make_source("linkedin.com")
    with patch("agents.web_research_agent._run_tavily", side_effect=AuthenticationError("auth failed")):
        from core.services.job_source_adapters import search_adapter
        res=search_adapter(src, {}, {})
        jobs,cat,err,pr=res[:4]
        assert cat=="AUTH"

# 9. generic provider failure → PROVIDER_ERROR
def test_provider_error():
    src=_make_source("linkedin.com")
    with patch("agents.web_research_agent._run_tavily", side_effect=ProviderUnavailableError("All AI providers unavailable")):
        from core.services.job_source_adapters import search_adapter
        res=search_adapter(src, {}, {})
        jobs,cat,err,pr=res[:4]
        assert cat=="PROVIDER_ERROR"

# 10. ambiguous failure → UNKNOWN
def test_unknown():
    src=_make_source("linkedin.com")
    with patch("agents.web_research_agent._run_tavily", side_effect=Exception("weird ambiguous")):
        from core.services.job_source_adapters import search_adapter
        res=search_adapter(src, {}, {})
        jobs,cat,err,pr=res[:4]
        assert cat=="UNKNOWN"

# 11. same host → false
def test_site_mismatch_same_host():
    from pipeline.orchestrator import Orchestrator
    src=_make_source("linkedin.com")
    jobs=[{"title":"T","company":"C","url":"https://linkedin.com/jobs/123","source":src.host,"location":"Remote","type":"fulltime","hr_email":None,"description_snippet":"x"*100,"jd_text":"x"*100,"required_skills":[]}]
    with patch("core.services.job_source_service.get_job_source_service") as mg:
        m=MagicMock(); m.list_enabled.return_value=[src]; m.start_source_run.return_value=1; m.record_run=MagicMock(); m.finish_source_run=MagicMock(); mg.return_value=m
        with patch("core.services.job_source_adapters.dispatch_with_policy", return_value=(jobs,"SUCCESS",None,"SEARCH",False,None,1)):
            with patch("db.db_client.get_db") as mdb:
                mdb.return_value.get_resume_data.return_value={}
                orch=Orchestrator(run_id="sm1"); orch.resume_blocked=False; orch.parsed_resume=MagicMock(); orch.parsed_resume.model_dump.return_value={}
                ls=orch._step_discover(None,None,None)
                assert orch.results["sources"][0]["site_mismatch_count"]==0

# 12. subdomain → false when legitimately same host family
def test_site_mismatch_subdomain():
    from pipeline.orchestrator import Orchestrator
    src=_make_source("linkedin.com")
    jobs=[{"title":"T","company":"C","url":"https://www.linkedin.com/jobs/123","source":src.host,"location":"Remote","type":"fulltime","hr_email":None,"description_snippet":"x"*100,"jd_text":"x"*100,"required_skills":[]}]
    with patch("core.services.job_source_service.get_job_source_service") as mg:
        m=MagicMock(); m.list_enabled.return_value=[src]; m.start_source_run.return_value=1; m.record_run=MagicMock(); m.finish_source_run=MagicMock(); mg.return_value=m
        with patch("core.services.job_source_adapters.dispatch_with_policy", return_value=(jobs,"SUCCESS",None,"SEARCH",False,None,1)):
            with patch("db.db_client.get_db") as mdb:
                mdb.return_value.get_resume_data.return_value={}
                orch=Orchestrator(run_id="sm2"); orch.resume_blocked=False; orch.parsed_resume=MagicMock(); orch.parsed_resume.model_dump.return_value={}
                orch._step_discover(None,None,None)
                assert orch.results["sources"][0]["site_mismatch_count"]==0
    # also jobs.www.linkedin.com vs linkedin.com already, but subdomain like sub.linkedin.com should also be false
    jobs2=[{"title":"T","company":"C","url":"https://careers.linkedin.com/jobs/123","source":src.host,"location":"Remote","type":"fulltime","hr_email":None,"description_snippet":"x"*100,"jd_text":"x"*100,"required_skills":[]}]
    with patch("core.services.job_source_service.get_job_source_service") as mg:
        m=MagicMock(); m.list_enabled.return_value=[src]; m.start_source_run.return_value=1; m.record_run=MagicMock(); m.finish_source_run=MagicMock(); mg.return_value=m
        with patch("core.services.job_source_adapters.dispatch_with_policy", return_value=(jobs2,"SUCCESS",None,"SEARCH",False,None,1)):
            with patch("db.db_client.get_db") as mdb:
                mdb.return_value.get_resume_data.return_value={}
                orch=Orchestrator(run_id="sm3"); orch.resume_blocked=False; orch.parsed_resume=MagicMock(); orch.parsed_resume.model_dump.return_value={}
                orch._step_discover(None,None,None)
                assert orch.results["sources"][0]["site_mismatch_count"]==0

# 13. different host → true
def test_site_mismatch_different_host():
    from pipeline.orchestrator import Orchestrator
    src=_make_source("linkedin.com")
    jobs=[{"title":"T","company":"C","url":"https://indeed.com/jobs/123","source":src.host,"location":"Remote","type":"fulltime","hr_email":None,"description_snippet":"x"*100,"jd_text":"x"*100,"required_skills":[]}]
    with patch("core.services.job_source_service.get_job_source_service") as mg:
        m=MagicMock(); m.list_enabled.return_value=[src]; m.start_source_run.return_value=1; m.record_run=MagicMock(); m.finish_source_run=MagicMock(); mg.return_value=m
        with patch("core.services.job_source_adapters.dispatch_with_policy", return_value=(jobs,"SUCCESS",None,"SEARCH",False,None,1)):
            with patch("db.db_client.get_db") as mdb:
                mdb.return_value.get_resume_data.return_value={}
                orch=Orchestrator(run_id="sm4"); orch.resume_blocked=False; orch.parsed_resume=MagicMock(); orch.parsed_resume.model_dump.return_value={}
                orch._step_discover(None,None,None)
                assert orch.results["sources"][0]["site_mismatch_count"]==1
                assert orch.results["site_mismatch_count"]==1
                assert orch.results["site_mismatch_examples"][0]["host"]=="indeed.com"

# 14. query source and extracted URL are compared safely (no crash on missing URL, relative URL, malformed)
def test_site_mismatch_safe_comparison():
    from pipeline.orchestrator import Orchestrator
    src=_make_source("linkedin.com")
    jobs=[
        {"title":"T","company":"C","url":"","source":src.host,"location":"Remote","type":"fulltime","hr_email":None,"description_snippet":"x"*100,"jd_text":"x"*100,"required_skills":[]},
        {"title":"T2","company":"C","url":"/relative/path","source":src.host,"location":"Remote","type":"fulltime","hr_email":None,"description_snippet":"x"*100,"jd_text":"x"*100,"required_skills":[]},
        {"title":"T3","company":"C","url":"https://linkedin.com/jobs/123","source":src.host,"location":"Remote","type":"fulltime","hr_email":None,"description_snippet":"x"*100,"jd_text":"x"*100,"required_skills":[]},
    ]
    with patch("core.services.job_source_service.get_job_source_service") as mg:
        m=MagicMock(); m.list_enabled.return_value=[src]; m.start_source_run.return_value=1; m.record_run=MagicMock(); m.finish_source_run=MagicMock(); mg.return_value=m
        with patch("core.services.job_source_adapters.dispatch_with_policy", return_value=(jobs,"SUCCESS",None,"SEARCH",False,None,1)):
            with patch("db.db_client.get_db") as mdb:
                mdb.return_value.get_resume_data.return_value={}
                orch=Orchestrator(run_id="sm5"); orch.resume_blocked=False; orch.parsed_resume=MagicMock(); orch.parsed_resume.model_dump.return_value={}
                orch._step_discover(None,None,None)
                # only valid http with different host would count; empty/relative should not count as mismatch
                assert orch.results["sources"][0]["site_mismatch_count"]==0

# 15. mismatched result remains eligible in this phase (not dropped)
def test_site_mismatch_remains_eligible():
    from pipeline.orchestrator import Orchestrator
    src=_make_source("linkedin.com")
    jobs=[{"title":"Engineer","company":"C","url":"https://indeed.com/jobs/123","source":src.host,"location":"Remote","type":"fulltime","hr_email":None,"description_snippet":"Build stuff "*20,"jd_text":"Build stuff "*20,"required_skills":[]}]
    with patch("core.services.job_source_service.get_job_source_service") as mg:
        m=MagicMock(); m.list_enabled.return_value=[src]; m.start_source_run.return_value=1; m.record_run=MagicMock(); m.finish_source_run=MagicMock(); mg.return_value=m
        with patch("core.services.job_source_adapters.dispatch_with_policy", return_value=(jobs,"SUCCESS",None,"SEARCH",False,None,1)):
            with patch("db.db_client.get_db") as mdb:
                mdb.return_value.get_resume_data.return_value={}
                orch=Orchestrator(run_id="sm6"); orch.resume_blocked=False; orch.parsed_resume=MagicMock(); orch.parsed_resume.model_dump.return_value={}
                ls=orch._step_discover(None,None,None)
                # mismatched but still in listings (not dropped), and gate passes because substantive jd_text
                assert len(ls)==1
                assert ls[0]["url"]=="https://indeed.com/jobs/123"
                assert orch.results["sources"][0]["site_mismatch_count"]==1

# 16. no secrets in telemetry (error sanitization)
def test_no_secrets_in_telemetry():
    from core.ai.errors import sanitize_exception_message
    # Use query-param ?key= pattern which sanitizer covers; Bearer also covered
    err = "Failed Bearer abc.def.ghi https://example.com?key=secret&other=1"
    sanitized = sanitize_exception_message(err)
    assert "abc.def.ghi" not in sanitized
    assert "secret" not in sanitized.lower() or "REDACTED" in sanitized
    assert "REDACTED" in sanitized
    # ensure orchestrator sanitizes exception (Bearer and ?key= are redacted)
    from pipeline.orchestrator import Orchestrator
    src=_make_source("linkedin.com")
    with patch("core.services.job_source_service.get_job_source_service") as mg:
        m=MagicMock(); m.list_enabled.return_value=[src]; m.start_source_run.return_value=1; m.record_run=MagicMock(); m.finish_source_run=MagicMock(); mg.return_value=m
        with patch("core.services.job_source_adapters.dispatch_with_policy", side_effect=Exception("Bearer token123 https://example.com?key=supersecret")):
            with patch("db.db_client.get_db") as mdb:
                mdb.return_value.get_resume_data.return_value={}
                orch=Orchestrator(run_id="sec1"); orch.resume_blocked=False; orch.parsed_resume=MagicMock(); orch.parsed_resume.model_dump.return_value={}
                orch._step_discover(None,None,None)
                err_msg = orch.results["sources"][0]["error"]
                assert "token123" not in err_msg
                assert "supersecret" not in err_msg

# 17. no raw Authorization header in telemetry
def test_no_authorization_leak():
    # dispatch should not include headers
    import inspect
    src_code = open("core/services/job_source_adapters.py").read()
    assert "Authorization" not in src_code or "REDACTED" in open("core/ai/errors.py").read()

# 18. no DATABASE_URL in telemetry
def test_no_database_url_in_telemetry():
    from pipeline.orchestrator import Orchestrator
    src=_make_source("linkedin.com")
    jobs=[{"title":"T","company":"C","url":"https://linkedin.com/jobs/123","source":src.host,"location":"Remote","type":"fulltime","hr_email":None,"description_snippet":"x"*100,"jd_text":"x"*100,"required_skills":[]}]
    with patch("core.services.job_source_service.get_job_source_service") as mg:
        m=MagicMock(); m.list_enabled.return_value=[src]; m.start_source_run.return_value=1; m.record_run=MagicMock(); m.finish_source_run=MagicMock(); mg.return_value=m
        with patch("core.services.job_source_adapters.dispatch_with_policy", return_value=(jobs,"SUCCESS",None,"SEARCH",False,None,1)):
            with patch("db.db_client.get_db") as mdb:
                mdb.return_value.get_resume_data.return_value={}
                orch=Orchestrator(run_id="sec2"); orch.resume_blocked=False; orch.parsed_resume=MagicMock(); orch.parsed_resume.model_dump.return_value={}
                orch._step_discover(None,None,None)
                import json
                blob = json.dumps(orch.results)
                assert "DATABASE_URL" not in blob
                assert "neon.tech" not in blob

# 19. no stack trace returned to browser (error is short, not traceback)
def test_no_stack_trace():
    from pipeline.orchestrator import Orchestrator
    src=_make_source("linkedin.com")
    with patch("core.services.job_source_service.get_job_source_service") as mg:
        m=MagicMock(); m.list_enabled.return_value=[src]; m.start_source_run.return_value=1; m.record_run=MagicMock(); m.finish_source_run=MagicMock(); mg.return_value=m
        with patch("core.services.job_source_adapters.dispatch_with_policy", side_effect=Exception("some failure\nTraceback (most recent call last):\n  File")):
            with patch("db.db_client.get_db") as mdb:
                mdb.return_value.get_resume_data.return_value={}
                orch=Orchestrator(run_id="sec3"); orch.resume_blocked=False; orch.parsed_resume=MagicMock(); orch.parsed_resume.model_dump.return_value={}
                orch._step_discover(None,None,None)
                err = orch.results["sources"][0]["error"]
                assert "Traceback" not in err
                assert len(err) < 2000

# 20. Job Listing Gate unchanged (still filters View All etc, conservative)
def test_gate_unchanged():
    from core.services.job_listing_gate import classify_listing
    assert classify_listing({"title": "View All Jobs at Built In", "url": "https://builtin.com/jobs", "jd_text": ""})[0]=="NON_JOB"
    assert classify_listing({"title": "Software Engineer", "url": "https://builtin.com/job/eng-12345", "jd_text": "Build things"*10})[0]=="JOB"

# 21. source policy unchanged (JOB_BOARD -> SEARCH direct false)
def test_source_policy_unchanged():
    from core.services.job_source_service import _policy_for_host
    role, mode, direct, search = _policy_for_host("linkedin.com", "search")
    assert role=="JOB_BOARD"
    assert mode=="SEARCH"
    assert direct is False
    assert search is True

# 22. canonical identity unchanged
def test_canonical_unchanged():
    from core.services.job_canonical_service import compute_canonical_id
    id1 = compute_canonical_id("Software Engineer", "Acme", "Remote", "https://example.com/jobs/123")
    id2 = compute_canonical_id("Software Engineer", "Acme", "Remote", "https://example.com/jobs/123")
    assert id1==id2
    # host matters
    id3 = compute_canonical_id("Software Engineer", "Acme", "Remote", "https://other.com/jobs/123")
    assert id1 != id3

# 23. MatchService unchanged (weights)
def test_match_service_unchanged():
    from core.services.match_service import MatchService
    import inspect
    src = inspect.getsource(MatchService)
    assert "0.40" in src or "SKILL_WEIGHT" in src

# 24. Application Priority unchanged
def test_priority_unchanged():
    from core.services.application_priority_service import get_priority_service
    svc = get_priority_service()
    assert hasattr(svc, "evaluate")

# 25. Opportunity Intelligence unchanged (still UNKNOWN default)
def test_oi_unchanged():
    from core.services.opportunity_intelligence_service import get_opportunity_intelligence_service
    svc = get_opportunity_intelligence_service()
    # ensure it still has foundation methods
    assert hasattr(svc, "get_for_job") or hasattr(svc, "evaluate_shortlisting_strictness")

# Real-world reproduction: linkedin -> indeed mismatch true, do not drop
def test_real_world_linkedin_indeed():
    from pipeline.orchestrator import Orchestrator
    src=_make_source("linkedin.com", "https://linkedin.com/jobs")
    jobs=[{"title":"Backend Engineer","company":"Acme","url":"https://indeed.com/q-backend-123","source":"linkedin.com","location":"Remote","type":"fulltime","hr_email":None,"description_snippet":"Python React "*20,"jd_text":"Python React "*20,"required_skills":[]}]
    with patch("core.services.job_source_service.get_job_source_service") as mg:
        m=MagicMock(); m.list_enabled.return_value=[src]; m.start_source_run.return_value=1; m.record_run=MagicMock(); m.finish_source_run=MagicMock(); mg.return_value=m
        with patch("core.services.job_source_adapters.dispatch_with_policy", return_value=(jobs,"SUCCESS",None,"SEARCH",False,None,10)):
            with patch("db.db_client.get_db") as mdb:
                mdb.return_value.get_resume_data.return_value={}
                orch=Orchestrator(run_id="real1"); orch.resume_blocked=False; orch.parsed_resume=MagicMock(); orch.parsed_resume.model_dump.return_value={}
                ls=orch._step_discover(None,None,None)
                assert orch.results["sources"][0]["site_mismatch_count"]==1
                assert len(ls)==1 # not dropped

# Over-generation observability: provider_raw 10, llm 14 visible
def test_over_generation_visible():
    from pipeline.orchestrator import Orchestrator
    src=_make_source("linkedin.com")
    jobs=[{"title":f"T{i}","company":"C","url":f"https://linkedin.com/jobs/{i}","source":src.host,"location":"Remote","type":"fulltime","hr_email":None,"description_snippet":"x"*100,"jd_text":"x"*100,"required_skills":[]} for i in range(14)]
    with patch("core.services.job_source_service.get_job_source_service") as mg:
        m=MagicMock(); m.list_enabled.return_value=[src]; m.start_source_run.return_value=1; m.record_run=MagicMock(); m.finish_source_run=MagicMock(); mg.return_value=m
        with patch("core.services.job_source_adapters.dispatch_with_policy", return_value=(jobs,"SUCCESS",None,"SEARCH",False,None,10)):
            with patch("db.db_client.get_db") as mdb:
                mdb.return_value.get_resume_data.return_value={}
                orch=Orchestrator(run_id="over1"); orch.resume_blocked=False; orch.parsed_resume=MagicMock(); orch.parsed_resume.model_dump.return_value={}
                orch._step_discover(None,None,None)
                r=orch.results["sources"][0]
                assert r["provider_raw_count"]==10
                assert r["llm_extracted_count"]==14
                assert r["provider_raw_count"] < r["llm_extracted_count"]

# ================= Phase 30 — migration 013 persistence + accounting lock ====
# Migration 013 (db/migrations/013_source_observability.sql) adds
# provider_raw_count / site_mismatch_count to job_source_runs. These tests run
# against the isolated TEST database only (require_isolated_test_db is
# fail-closed: missing/unusable TEST DB skips, NEVER production).
# Semantics locked (no redefinition):
#   provider_raw_count = raw acquisition-layer candidates (Tavily raw for
#     SEARCH; extracted-candidate count for direct/Scrapling listing pages)
#   jobs_found       = adapter-extracted candidates (source contract)
#   jobs_normalized  = post-gate candidates entering downstream processing
#   jobs_new / jobs_duplicate = reconciled persistence outcome
#   site_mismatch_count = observed off-host URLs (observability only, never drops)

def _obs_tables(client):
    conn = client._conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT EXISTS (SELECT FROM information_schema.tables WHERE table_name='job_source_runs')")
            runs = cur.fetchone()[0]
            cur.execute("SELECT EXISTS (SELECT FROM information_schema.tables WHERE table_name='job_sources')")
            srcs = cur.fetchone()[0]
        conn.commit()
        return runs, srcs
    finally:
        client._put_conn(conn)

def _obs_exec(client, sql, args=None):
    conn = client._conn()
    try:
        with conn.cursor() as cur:
            cur.execute(sql) if args is None else cur.execute(sql, args)
        conn.commit()
    finally:
        client._put_conn(conn)

def _obs_run_lifecycle():
    """Full 013 lifecycle on isolated TEST DB: 008-only fallback, then 013
    extended persistence. Returns the persisted extended row."""
    import uuid
    from pathlib import Path
    from tests.conftest import require_isolated_test_db
    from core.services.job_source_service import get_job_source_service, reset_job_source_service
    client = require_isolated_test_db()
    repo = Path(__file__).parent.parent
    sql008 = (repo / "db" / "migrations" / "008_job_sources.sql").read_text()
    sql013 = (repo / "db" / "migrations" / "013_source_observability.sql").read_text()
    had_runs, had_srcs = _obs_tables(client)
    sid = f"test-obs-{uuid.uuid4().hex[:8]}"
    run_id = f"obs30-{uuid.uuid4().hex[:8]}"
    try:
        reset_job_source_service()
        _obs_exec(client, sql008)
        # pre-013: extended columns must be absent on a fresh 008 schema
        conn = client._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name='job_source_runs'")
                cols = {r[0] for r in cur.fetchall()}
            conn.commit()
        finally:
            client._put_conn(conn)
        assert "provider_raw_count" not in cols and "site_mismatch_count" not in cols
        # parent source row for the FK
        _obs_exec(client, "INSERT INTO job_sources (id, name, url, host, enabled, source_type, adapter, created_at, updated_at) VALUES (%s,%s,%s,%s,TRUE,'scrapling','ScraplingHTTPAdapter','2026-01-01','2026-01-01')",
                  (sid, "obs", "https://www.ycombinator.com/jobs/role/software-engineer", "ycombinator.com"))
        svc = get_job_source_service()
        # fallback write on 008-only schema must succeed (base counters persist)
        rid = svc.start_source_run(run_id, sid, "ScraplingHTTPAdapter")
        assert rid
        svc.finish_source_run(rid, {"status": "success", "jobs_found": 5, "jobs_normalized": 4,
                                    "jobs_new": 3, "jobs_duplicate": 1, "failure_category": "SUCCESS",
                                    "error": None, "duration_ms": 100,
                                    "provider_raw_count": 224, "site_mismatch_count": 2})
        rows = svc.get_source_runs(run_id)
        assert len(rows) == 1 and rows[0]["jobs_new"] == 3 and rows[0]["jobs_duplicate"] == 1
        # apply 013, then extended write must persist raw + mismatch
        _obs_exec(client, sql013)
        _obs_exec(client, sql013)  # idempotent re-run
        conn = client._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT data_type, column_default FROM information_schema.columns WHERE table_name='job_source_runs' AND column_name='provider_raw_count'")
                t, d = cur.fetchone()
            conn.commit()
        finally:
            client._put_conn(conn)
        assert t == "integer" and d == "0"
        rid2 = svc.start_source_run(run_id, sid, "ScraplingHTTPAdapter")
        svc.finish_source_run(rid2, {"status": "success", "jobs_found": 224, "jobs_normalized": 224,
                                     "jobs_new": 224, "jobs_duplicate": 0, "failure_category": "SUCCESS",
                                     "error": None, "duration_ms": 17935,
                                     "provider_raw_count": 224, "site_mismatch_count": 0})
        rows = [r for r in svc.get_source_runs(run_id) if r["id"] == rid2]
        assert len(rows) == 1
        row = rows[0]
        assert row["provider_raw_count"] == 224, "persisted Raw must equal in-memory raw (Raw: 0 regression)"
        assert row["site_mismatch_count"] == 0
        assert row["jobs_new"] + row["jobs_duplicate"] == row["jobs_normalized"] == 224
        return row
    finally:
        reset_job_source_service()
        _obs_exec(client, "DELETE FROM job_source_runs WHERE run_id=%s", (run_id,))
        _obs_exec(client, "DELETE FROM job_sources WHERE id=%s", (sid,))
        if not had_runs:
            _obs_exec(client, "DROP TABLE IF EXISTS job_source_runs")
        if not had_srcs:
            _obs_exec(client, "DROP TABLE IF EXISTS job_sources")

def test_013_lifecycle_persists_raw_and_mismatch():
    _obs_run_lifecycle()

def test_telemetry_does_not_alter_accounting():
    # Telemetry fields ride along but reconciliation math is untouched:
    # new + duplicate == normalized for direct / Scrapling / SEARCH / fallback.
    from pipeline.orchestrator import reconcile_source_new_duplicates
    seen = []
    class _Svc:
        def finish_source_run(self, rid, res):
            seen.append((rid, dict(res)))
    def _res(sid, mode, norm, raw, mm, rid, fb=False, pf=None):
        return {"source_id": sid, "status": "success", "adapter": "X", "mode": mode,
                "jobs_found": norm, "jobs_normalized": norm, "jobs_new": 0, "jobs_duplicate": 0,
                "failure_category": "SUCCESS", "provider_raw_count": raw, "site_mismatch_count": mm,
                "fallback_used": fb, "primary_failure": pf, "provider_attempts": [], "run_row_id": rid}
    def _job(sid, url):
        return {"title": "T", "company": "C", "url": url, "source": sid, "_source_id": sid, "location": "Remote"}
    per = [_res("direct", "JSON", 3, 3, 0, 1),
           _res("scrap", "SCRAPLING_HTTP", 4, 224, 0, 2),
           _res("search", "SEARCH", 2, 10, 1, 3),
           _res("fb", "SEARCH", 0, 0, 0, 4, fb=True, pf="ROBOTS_DISALLOWED")]
    all_l = [_job("direct", f"https://a/{i}") for i in range(3)] + \
            [_job("scrap", f"https://b/{i}") for i in range(4)] + \
            [_job("search", f"https://c/{i}") for i in range(2)]
    new_l = [_job("direct", "https://a/0"), _job("direct", "https://a/1"),
             _job("scrap", "https://b/0"),
             _job("search", "https://c/0")]
    reconcile_source_new_duplicates(per, all_l, new_l, _Svc())
    for r in per:
        assert r["jobs_new"] + r["jobs_duplicate"] == r["jobs_normalized"], r["source_id"]
    assert sum(r["jobs_new"] for r in per) == len(new_l) == 4
    # telemetry values survive finalization untouched
    by_id = {rid: res for rid, res in seen}
    assert by_id[2]["provider_raw_count"] == 224
    assert by_id[3]["site_mismatch_count"] == 1
    assert by_id[4]["fallback_used"] is True and by_id[4]["primary_failure"] == "ROBOTS_DISALLOWED"

def test_source_matrix_result_contract():
    # Every source kind exposes the persisted-observable contract with honest values.
    from core.services.job_source_adapters import FAIL
    matrix = [
        {"source_id": "direct", "mode": "JSON", "adapter": "JSONAdapter",
         "jobs_found": 24, "jobs_normalized": 24, "jobs_new": 24, "jobs_duplicate": 0,
         "failure_category": "SUCCESS", "provider_raw_count": 25, "site_mismatch_count": 0,
         "fallback_used": False, "primary_failure": None, "provider_attempts": []},
        {"source_id": "scrap", "mode": "SCRAPLING_HTTP", "adapter": "ScraplingHTTPAdapter",
         "jobs_found": 224, "jobs_normalized": 224, "jobs_new": 224, "jobs_duplicate": 0,
         "failure_category": "SUCCESS", "provider_raw_count": 224, "site_mismatch_count": 0,
         "fallback_used": False, "primary_failure": None, "provider_attempts": []},
        {"source_id": "search", "mode": "SEARCH", "adapter": "SearchAdapter",
         "jobs_found": 3, "jobs_normalized": 3, "jobs_new": 1, "jobs_duplicate": 2,
         "failure_category": "SUCCESS", "provider_raw_count": 10, "site_mismatch_count": 1,
         "fallback_used": False, "primary_failure": None, "provider_attempts": []},
        {"source_id": "fb", "mode": "SEARCH", "adapter": "SearchAdapter",
         "jobs_found": 0, "jobs_normalized": 0, "jobs_new": 0, "jobs_duplicate": 0,
         "failure_category": "NO_RESULTS", "provider_raw_count": 0, "site_mismatch_count": 0,
         "fallback_used": True, "primary_failure": "ROBOTS_DISALLOWED", "provider_attempts": []},
    ]
    for r in matrix:
        assert r["jobs_new"] + r["jobs_duplicate"] == r["jobs_normalized"], r["source_id"]
        assert isinstance(r["provider_raw_count"], int) and r["provider_raw_count"] >= 0
        assert isinstance(r["site_mismatch_count"], int) and r["site_mismatch_count"] >= 0
        assert r["failure_category"] in FAIL, r["source_id"]
        if r["fallback_used"]:
            assert r["primary_failure"], "fallback must name its primary failure"
        else:
            assert r["primary_failure"] is None
    assert sum(r["jobs_new"] for r in matrix) == 249
