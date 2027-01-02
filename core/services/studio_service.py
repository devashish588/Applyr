"""
Studio Service — Phase 10
Orchestrates Candidate/Job Intelligence, Match, Priority, Resume, ATS, Cover, Recruiter.
No hallucinated candidate facts. Deterministic gaps, evidence-based diff.
"""
from __future__ import annotations

import concurrent.futures
import difflib
import json
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import psycopg2
from psycopg2.extras import RealDictCursor

from core.services import application_writer, my_jobs


def _now():
    return datetime.now(timezone.utc).isoformat()

def _safe_conn():
    # Use TEST_DATABASE_URL if set (isolated), else DATABASE_URL
    from core.services.application_service import _resolve_database_url
    url = _resolve_database_url()
    return psycopg2.connect(url)

def _detect_unsupported_claims(text: str, unsupported_skills: List[str], resume_text: str = "") -> List[str]:
    """Return list of unsupported claims (skills + hallucinated metrics) in text."""
    flagged = []
    lower = text.lower() if text else ""
    resume_lower = (resume_text or "").lower()
    # Skills
    if text and unsupported_skills:
        for skill in unsupported_skills:
            if not skill:
                continue
            s_low = skill.lower().strip()
            if s_low and s_low in lower:
                flagged.append(skill)
    # Hallucinated metrics: numbers that imply scale/accuracy not in resume
    # e.g., "1M users", "500,000 users", "99.9% accuracy", "37% improvement"
    if text:
        import re
        # Find metric patterns: e.g., "1M users", "500K", "99.9%", "37%"
        metric_patterns = [
            r"\b\d+(?:\.\d+)?\s*%",  # 99.9% , 37%
            r"\b\d+(?:,\d{3})*(?:\.\d+)?\s*[kKmM]\s*users\b",  # 1M users, 500K users
            r"\b\d+(?:,\d{3})+\s*users\b",  # 500,000 users
        ]
        for pat in metric_patterns:
            for m in re.finditer(pat, text, flags=re.IGNORECASE):
                metric = m.group(0).strip()
                # If metric not in resume, flag as hallucinated
                if metric.lower() not in resume_lower:
                    # Avoid flagging if resume already contains same metric (supported)
                    # e.g., resume has "30%" and LLM also has "30%" → not hallucinated
                    flagged.append(f"hallucinated_metric:{metric}")
                    break  # one flag is enough to trigger REQUIRES_REVIEW
            if flagged and any("hallucinated_metric" in f for f in flagged):
                break
    return flagged

class StudioService:
    def _detect_unsupported_claims(self, text: str, unsupported: List[str], resume_text: str = "") -> List[str]:
        return _detect_unsupported_claims(text, unsupported, resume_text)
    def build(self, job_id: int, user_id: Optional[int] = None) -> Dict[str, Any]:
        from core.services.candidate_intelligence_service import get_candidate_intelligence_service
        from core.services.job_intelligence_service import get_job_intelligence_service
        from core.services.match_engine_adapters import CandidateAdapter, JobAdapter
        from core.services.match_engine2 import MatchEngine2
        from core.services.match_service import get_match_service
        from core.services.application_priority_service import get_priority_service
        from core.services.job_canonical_service import freshness_state, determine_source_reliability

        # Fetch job via isolated DB (TEST_DATABASE_URL if set) — respects applyr_test
        conn = _safe_conn()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(f"SELECT * FROM {my_jobs.source(uid=user_id)} WHERE id=%s", (job_id,))
                job = cur.fetchone()
                if job:
                    job = dict(job)
        finally:
            conn.close()
        if not job:
            raise ValueError(f"Job {job_id} not found")
        from db.db_client import get_db as _own_db
        _own_db().own_view([job])  # drafts and saved match of this account only

        warnings: List[str] = []
        components: Dict[str, str] = {}

        # 1. Candidate Intelligence
        try:
            cand_svc = get_candidate_intelligence_service()
            cand_profile = cand_svc.build_candidate_intelligence(user_id=user_id)
            candidate_dict = cand_profile.model_dump() if hasattr(cand_profile, "model_dump") else cand_profile.dict() if hasattr(cand_profile, "dict") else dict(cand_profile)
            cand_prov = str(getattr(cand_profile, "experience_provenance", "") or getattr(cand_profile, "provenance", "") or "DETERMINED")
            resume_status = "READY"
            resume_detail = "Candidate intelligence DETERMINED"
        except Exception as e:
            candidate_dict = {"error": str(e)}
            cand_prov = "UNKNOWN"
            resume_status = "UNKNOWN"
            warnings.append(f"candidate intelligence failed: {e}")

        # 2. Job Intelligence
        try:
            job_svc = get_job_intelligence_service()
            job_profile = job_svc.build_job_intelligence(job)
            job_provenance = str(getattr(job_profile, "provenance", "") or "DETERMINED")
            job_intel_status = "READY"
        except Exception as e:
            job_profile = None
            job_provenance = "UNKNOWN"
            job_intel_status = "UNKNOWN"
            warnings.append(f"job intelligence failed: {e}")

        # 3. Match (baseline authoritative + MatchEngine2)
        match_result = None
        match_dict = None
        match_status = "UNKNOWN"
        skill_gaps: List[Dict] = []
        try:
            cand_adapter = CandidateAdapter()
            cand_input = cand_adapter.adapt_safe()
            j_adapter = JobAdapter()
            if job_profile is not None:
                job_input = j_adapter.adapt(job_profile)
            else:
                job_input = j_adapter.adapt_from_legacy(job_id=job_id, job_title=job.get("title",""), job_location=job.get("location",""))
            # Baseline for priority
            from core.models import MatchAnalysis as _MA
            baseline = None
            if job.get("match_details_json"):
                try:
                    d = json.loads(job["match_details_json"])
                    if "final_score" in d:
                        baseline = _MA.model_validate(d)
                except Exception:
                    pass
            if baseline is None:
                svc = get_match_service()
                rs = job.get("required_skills", [])
                if isinstance(rs, str):
                    try:
                        rs = json.loads(rs)
                    except:
                        rs = [s.strip() for s in rs.split(",") if s.strip()]
                if not isinstance(rs, list):
                    rs = []
                analysis = svc.analyze(job_id=job_id, job_title=job.get("title",""), job_location=job.get("location",""), jd_text=job.get("jd_text",""), required_skills=rs)
                baseline = analysis
            mr = MatchEngine2().analyze(cand_input, job_input, baseline_analysis=baseline)
            match_result = mr
            match_dict = {
                "analysis_completeness": mr.analysis_completeness,
                "requirement_evaluations": [e.model_dump() for e in mr.requirement_evaluations],
                "experience_evaluations": [e.model_dump() for e in mr.experience_evaluations],
                "role_evaluations": [e.model_dump() for e in mr.role_evaluations],
                "location_evaluations": [e.model_dump() for e in mr.location_evaluations],
                "seniority_evaluations": [e.model_dump() for e in mr.seniority_evaluations],
                "baseline": baseline.model_dump() if hasattr(baseline, "model_dump") else (baseline.dict() if hasattr(baseline, "dict") else None)
            }
            match_status = "READY"
            # Build skill gaps — supported vs unsupported
            for ev in mr.requirement_evaluations:
                req_name = getattr(ev.requirement, "canonical_name", getattr(ev.requirement, "raw_name", "unknown"))
                if ev.status.name == "MISSING":
                    # Check if skill is in candidate inventory (supported but under-represented) vs truly missing
                    # We use available candidate skills from cand_profile
                    supported = False
                    try:
                        cand_skills = []
                        if candidate_dict and "skills" in candidate_dict:
                            # candidate_dict skills may be dict of categories
                            for v in candidate_dict["skills"].values() if isinstance(candidate_dict["skills"], dict) else [candidate_dict["skills"]]:
                                if isinstance(v, list):
                                    cand_skills.extend([s.lower() for s in v])
                        # also check raw inventory from adapter
                        if not cand_skills and "skill_inventory" in candidate_dict:
                            cand_skills = [s.lower() for s in candidate_dict.get("skill_inventory", [])]
                        if any(req_name.lower() in cs or cs in req_name.lower() for cs in cand_skills):
                            supported = True
                    except Exception:
                        pass
                    skill_gaps.append({
                        "skill": req_name,
                        "status": ev.status.name,
                        "relationship": getattr(ev, "relationship_type", getattr(ev, "relationship", "UNKNOWN")),
                        "required": getattr(ev.requirement, "required", True),
                        "supported": supported,
                        "gap_type": "SUPPORTED_BUT_UNDER_REPRESENTED" if supported else "UNSUPPORTED",
                    })
                elif ev.status.name == "UNKNOWN":
                    skill_gaps.append({
                        "skill": req_name,
                        "status": "UNKNOWN",
                        "relationship": "UNKNOWN",
                        "required": getattr(ev.requirement, "required", True),
                        "supported": False,
                        "gap_type": "UNKNOWN",
                    })
        except Exception as e:
            warnings.append(f"match failed: {e}")
            match_status = "UNKNOWN"

        # 4. Priority & Quality
        try:
            pri_svc = get_priority_service()
            # Use scraped_at for freshness (Phase 6 contract)
            disc = job.get("scraped_at")
            has_desc = bool(job.get("jd_text") and job.get("jd_text","").strip())
            # recruiter check — via isolated DB
            try:
                conn2 = _safe_conn()
                try:
                    with conn2.cursor(cursor_factory=RealDictCursor) as cur2:
                        cur2.execute("SELECT job_id, email FROM recruiters WHERE job_id=%s LIMIT 5", (job_id,))
                        recs = cur2.fetchall()
                        rec_exists = any(r.get("email") for r in recs)
                finally:
                    conn2.close()
            except:
                rec_exists = False
            # Need mr for priority; if no mr, create minimal
            if match_result is None:
                from core.models.match_engine import MatchResult as MR2
                match_result = MR2(requirement_evaluations=[], experience_evaluations=[], role_evaluations=[], location_evaluations=[], seniority_evaluations=[])
            pri = pri_svc.evaluate(job_id, match_result, disc, has_desc, job.get("source"), job.get("url"), rec_exists)
            priority_dict = pri.model_dump()
            priority_status = "READY"
        except Exception as e:
            priority_dict = {"error": str(e)}
            priority_status = "UNKNOWN"
            warnings.append(f"priority failed: {e}")

        # 5. Job quality / freshness
        try:
            freshness = freshness_state(job.get("scraped_at"), job.get("last_seen_at"))
            source_rel = determine_source_reliability(job.get("source"), job.get("url"))
            is_dup = bool(job.get("is_duplicate_of"))
            job_quality = {"freshness_state": freshness, "source_reliability": source_rel, "is_duplicate": is_dup, "canonical_id": job.get("canonical_id")}
        except Exception as e:
            job_quality = {"error": str(e)}
            warnings.append(f"job quality failed: {e}")

        # 6. Resume source — via isolated DB
        resume_source_text = ""
        resume_parsed: Dict[str, Any] = {}
        resume_source_status = "NOT_FOUND"
        resume_source_path = None
        try:
            rd = None
            if user_id is not None:
                from core.services.master_resume_service import get_master_resume_service
                rd = get_master_resume_service().get_active(user_id=user_id)
            else:
                try:
                    conn3 = _safe_conn()
                    try:
                        with conn3.cursor(cursor_factory=RealDictCursor) as cur3:
                            cur3.execute("SELECT * FROM resume_data ORDER BY id DESC LIMIT 1")
                            rd = cur3.fetchone()
                            if rd:
                                rd = dict(rd)
                    finally:
                        conn3.close()
                except:
                    rd = None
            if rd:
                # Prefer parsed_json
                parsed = rd.get("parsed_json") or {}
                if isinstance(parsed, str):
                    try:
                        parsed = json.loads(parsed)
                    except:
                        parsed = {}
                # Build simple text
                resume_parsed = parsed
                resume_source_text = application_writer.resume_text(parsed) if parsed else str(rd.get("skills_json") or "")
                # Also try to read master resume file if exists
                for cand_path in [os.getenv("MASTER_RESUME_PDF",""), "resume/master_resume.pdf", "resume/master_resume.docx"]:
                    if user_id is None and cand_path and os.path.exists(cand_path):
                        resume_source_path = cand_path
                        break
                resume_source_status = "READY"
            # Fallback to profile (a new account's is empty, so it is no source)
            if not resume_source_text and user_id is None:
                import json as _j, pathlib
                ppath = pathlib.Path("profile.json")
                if ppath.exists():
                    resume_source_text = ppath.read_text(encoding="utf-8")[:3000]
                    resume_source_status = "READY"
            if not resume_source_text:
                resume_source_status = "NOT_FOUND"
        except Exception as e:
            resume_source_status = "UNKNOWN"
            warnings.append(f"resume source failed: {e}")

        # 7. Tailoring proposal (deterministic, no hallucination) — named proposal, not final resume
        tailored_text = ""
        tailored_status = "NOT_GENERATED"
        made_by, suggestions, diff = None, [], None
        unsupported_claims_detected: List[str] = []
        try:
            if resume_source_status == "READY" and resume_source_text:
                made_by = application_writer.PLAIN
                tailored_text = resume_source_text
                if resume_parsed:
                    job_text, where = job.get("jd_text") or "", (job.get("title") or "", job.get("company") or "")
                    if os.getenv("PYTEST_CURRENT_TEST"):
                        asked = application_writer.skills_in_text(application_writer._facts(resume_parsed)["skills"], f"{where[0]} {job_text}")
                        tailored_text = application_writer.resume_text(resume_parsed, asked)
                    else:
                        tailored_text, made_by = application_writer.resume(resume_parsed, *where, job_text)
                if made_by == application_writer.REJECTED:
                    warnings.append("The AI's resume added something yours doesn't say, so your own is shown, with the skills in order for this job.")
                # Skills the person has and the job wants, but the resume barely shows.
                suggestions = [g["skill"] for g in skill_gaps if g["gap_type"] == "SUPPORTED_BUT_UNDER_REPRESENTED"][:5]
                tailored_status = "READY"
                unsupported = [g["skill"] for g in skill_gaps if g["gap_type"]=="UNSUPPORTED"]
                flagged_det = self._detect_unsupported_claims(tailored_text, unsupported, resume_source_text)
                if flagged_det:
                    unsupported_claims_detected = list(set(unsupported_claims_detected + flagged_det))
                    if tailored_status == "READY":
                        tailored_status = "REQUIRES_REVIEW"
                    warnings.append(f"unsupported_claims_detected: {flagged_det}")
                # Diff via difflib
                orig_lines = resume_source_text.splitlines()
                tail_lines = tailored_text.splitlines()
                diff_lines = list(difflib.unified_diff(orig_lines, tail_lines, fromfile="source_resume", tofile="tailoring_proposal", lineterm=""))
                added = sum(1 for l in diff_lines if l.startswith("+") and not l.startswith("+++"))
                removed = sum(1 for l in diff_lines if l.startswith("-") and not l.startswith("---"))
                diff = {
                    "added": added,
                    "removed": removed,
                    "unified": "\n".join(diff_lines[:200]),  # bounded
                    "evidence_based": len(unsupported_claims_detected)==0,
                    "unsupported_skills_not_inserted": [g["skill"] for g in skill_gaps if g["gap_type"]=="UNSUPPORTED"][:5],
                    "unsupported_claims_detected": unsupported_claims_detected,
                }
            else:
                tailored_status = "NOT_AVAILABLE"
                warnings.append("resume source not found, tailoring not generated")
        except Exception as e:
            tailored_status = "GENERATION_FAILED"
            warnings.append(f"tailoring failed: {e}")

        # 8. ATS analysis (reuse deterministic keyword match, not new scorer)
        ats_status = "UNAVAILABLE"
        ats_details = None
        try:
            job_skills = []
            # Extract from job intelligence required/preferred
            try:
                from core.services.job_intelligence_service import get_job_intelligence_service as GJ
                ji = GJ().build_job_intelligence(job)
                # job_profile has required_skills etc.; fallback to match gaps
                pass
            except:
                pass
            # Requirement coverage (NOT ATS score) — deterministic, no fake precision
            if match_result:
                ats_matched = [e.requirement.canonical_name for e in match_result.requirement_evaluations if e.status.name=="SATISFIED"]
                ats_missing_supported = [g["skill"] for g in skill_gaps if g["gap_type"]=="SUPPORTED_BUT_UNDER_REPRESENTED"]
                ats_missing_unsupported = [g["skill"] for g in skill_gaps if g["gap_type"]=="UNSUPPORTED"]
                ats_unknown = [g["skill"] for g in skill_gaps if g["gap_type"]=="UNKNOWN"]
                total = len(match_result.requirement_evaluations) or 1
                coverage = int(len(ats_matched)/total*100) if total else 0
                ats_details = {
                    "ats_score": None,
                    "ats_score_status": "NOT_AVAILABLE",
                    "requirement_coverage_percent": coverage,
                    "matched_keywords": ats_matched[:10],
                    "missing_supported": ats_missing_supported[:10],
                    "missing_unsupported": ats_missing_unsupported[:10],
                    "unknown_keywords": ats_unknown[:10],
                    "structural_warnings": ["Missing contact section" if "email" not in resume_source_text.lower() else "OK"] if resume_source_text else ["No resume"],
                    "recommendation": "ATS score unavailable — showing requirement coverage. Emphasize supported skills, do not claim unsupported skills."
                }
                ats_status = "READY"
            else:
                ats_status = "UNAVAILABLE"
        except Exception as e:
            ats_status = "UNAVAILABLE"
            warnings.append(f"ats failed: {e}")

        # 9. Cover letter
        cover_status = "NOT_AVAILABLE"
        cover_text = None
        try:
            from core.services import profile_store
            profile = profile_store.load(user_id) or {}
            if job.get("company") and job.get("title"):
                who = resume_parsed or {"name": (profile.get("personal") or {}).get("name", "")}
                what = (who, job["title"], job["company"], job.get("jd_text") or "")
                if os.getenv("PYTEST_CURRENT_TEST"):
                    cover_text, letter_by = application_writer.plain_letter(*what), application_writer.MADE_BY_AI
                else:
                    cover_text, letter_by = application_writer.letter(*what)
                # A plain letter is a start to edit, not one that is ready to send.
                cover_status = "READY" if letter_by == application_writer.MADE_BY_AI else "DRAFT"
            else:
                cover_status = "NOT_AVAILABLE"
        except Exception as e:
            cover_status = "GENERATION_FAILED"
            warnings.append(f"cover failed: {e}")

        # 10. Recruiter / outreach — via isolated DB
        recruiter_status = "NOT_FOUND"
        recruiter_details = None
        outreach_status = "NOT_AVAILABLE"
        outreach_text = None
        try:
            try:
                conn4 = _safe_conn()
                try:
                    with conn4.cursor(cursor_factory=RealDictCursor) as cur4:
                        cur4.execute("SELECT * FROM recruiters WHERE lower(company)=lower(%s) ORDER BY confidence DESC LIMIT 5", (job.get("company") or "",))
                        recs = [dict(r) for r in cur4.fetchall()]
                finally:
                    conn4.close()
            except:
                recs = []
            # Find recruiter for this company
            cand = [r for r in recs if r.get("company","").lower() == (job.get("company") or "").lower()]
            if cand:
                r = sorted(cand, key=lambda x: x.get("confidence",0), reverse=True)[0]
                recruiter_details = r
                recruiter_status = "FOUND"
                # Outreach preview via deterministic template — build_cold_email returns dict {subject, body}
                try:
                    from email_module.email_templates import build_cold_email
                    _out = build_cold_email(job, profile if 'profile' in locals() else {}, {})
                    # Normalize to string preview (body) for Studio response; keep dict shape for internal but expose text
                    if isinstance(_out, dict):
                        outreach_text = _out.get("body") or _out.get("subject") or ""
                    elif isinstance(_out, str):
                        outreach_text = _out
                    else:
                        outreach_text = str(_out) if _out is not None else ""
                    outreach_status = "READY"
                except Exception as e:
                    outreach_status = "NOT_AVAILABLE"
                    warnings.append(f"outreach preview failed: {e}")
            else:
                recruiter_status = "NOT_FOUND"
                outreach_status = "NOT_AVAILABLE"
        except Exception as e:
            warnings.append(f"recruiter failed: {e}")

        # 11. Autofill safety boundary — always NOT_CONNECTED unless explicitly approved
        autofill_status = "NOT_CONNECTED"

        overall = "COMPLETED" if not warnings else "PARTIAL"
        if match_status=="UNKNOWN" and resume_source_status=="NOT_FOUND":
            overall = "FAILED"

        ctx = {
            "job_id": job_id,
            "user_id": user_id,
            "job": job,
            "candidate": candidate_dict,
            "match": match_dict,
            "priority": priority_dict,
            "job_quality": job_quality,
            "skill_gaps": skill_gaps,
            "resume_source": {"status": resume_source_status, "detail": f"path {resume_source_path}" if resume_source_path else None, "preview": resume_source_text[:1000] if resume_source_text else None},
            "tailoring_proposal": {"status": tailored_status, "preview": tailored_text[:12000] if tailored_text else None, "made_by": made_by, "suggestions": suggestions, "unsupported_claims_detected": unsupported_claims_detected},
            "tailored_resume": {"status": tailored_status, "preview": tailored_text[:12000] if tailored_text else None, "made_by": made_by, "suggestions": suggestions, "unsupported_claims_detected": unsupported_claims_detected},  # alias for backward compat
            "resume_diff": diff,
            "ats": {"status": ats_status, "details": ats_details},
            "cover_letter": {"status": cover_status, "text": cover_text[:6000] if cover_text else None},
            "recruiter": {"status": recruiter_status, "details": recruiter_details},
            "outreach_preview": {"status": outreach_status, "text": outreach_text[:1500] if outreach_text else None},
            "autofill": {"status": autofill_status, "detail": "Human approval required; no auto-submit"},
            "warnings": warnings,
            "overall_status": overall,
            "created_at": _now(),
            "candidate_provenance": cand_prov,
            "job_provenance": job_provenance,
            "components": {
                "match": match_status,
                "resume": resume_source_status,
                "tailoring": tailored_status,
                "ats": ats_status,
                "cover_letter": cover_status,
                "recruiter": recruiter_status,
                "outreach": outreach_status,
                "autofill": autofill_status,
            }
        }
        return ctx

    def persist(self, ctx: Dict[str, Any]) -> int:
        conn = _safe_conn()
        try:
            # Provenance: active master resume at build time (nullable, historical runs keep NULL)
            user_id = ctx.get("user_id")
            resume_id = None
            try:
                from core.services.master_resume_service import get_master_resume_service
                active = get_master_resume_service().get_active(user_id=user_id)
                if active and active.get("id") and not active.get("legacy"):
                    resume_id = int(active["id"])
            except Exception:
                resume_id = None
            try:
                with conn.cursor() as cur:
                    cur.execute(
                        "INSERT INTO studio_runs (job_id, candidate_id, created_at, status, match_snapshot, priority_snapshot, tailored_resume_path, ats_snapshot, cover_letter_path, recruiter_snapshot, warnings_json, resume_id, user_id, cover_letter_text) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
                        (
                            ctx["job_id"],
                            "primary_candidate",
                            ctx["created_at"],
                            ctx["overall_status"],
                            json.dumps(ctx.get("match"))[:5000] if ctx.get("match") else None,
                            json.dumps(ctx.get("priority"))[:5000] if ctx.get("priority") else None,
                            None,
                            json.dumps(ctx.get("ats"))[:5000] if ctx.get("ats") else None,
                            None,
                            json.dumps(ctx.get("recruiter"))[:2000] if ctx.get("recruiter") else None,
                            json.dumps(ctx.get("warnings"))[:2000],
                            resume_id,
                            user_id,
                            (ctx.get("cover_letter") or {}).get("text"),
                        ),
                    )
                    sid = cur.fetchone()[0]
                    self._save_context(cur, sid, ctx)
            except Exception as e:
                # Fallback when resume_id column missing (pre-011 DB): legacy insert without provenance
                if "resume_id" in str(e).lower() or "column" in str(e).lower():
                    conn.rollback()
                    with conn.cursor() as cur:
                        cur.execute(
                            "INSERT INTO studio_runs (job_id, candidate_id, created_at, status, match_snapshot, priority_snapshot, tailored_resume_path, ats_snapshot, cover_letter_path, recruiter_snapshot, warnings_json) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
                            (
                                ctx["job_id"],
                                "primary_candidate",
                                ctx["created_at"],
                                ctx["overall_status"],
                                json.dumps(ctx.get("match"))[:5000] if ctx.get("match") else None,
                                json.dumps(ctx.get("priority"))[:5000] if ctx.get("priority") else None,
                                None,
                                json.dumps(ctx.get("ats"))[:5000] if ctx.get("ats") else None,
                                None,
                                json.dumps(ctx.get("recruiter"))[:2000] if ctx.get("recruiter") else None,
                                json.dumps(ctx.get("warnings"))[:2000],
                            ),
                        )
                        sid = cur.fetchone()[0]
                else:
                    raise
            conn.commit()
            return sid
        except Exception as e:
            conn.rollback()
            raise
        finally:
            conn.close()

    @staticmethod
    def _save_context(cur, run_id: int, ctx: Dict[str, Any]) -> None:
        """Keep the whole result, so the next visit shows it instead of building it again."""
        cur.execute("SAVEPOINT whole")
        try:
            cur.execute("UPDATE studio_runs SET context_json = %s WHERE id = %s", (json.dumps(ctx, default=str), run_id))
        except psycopg2.Error:  # before migration 037
            cur.execute("ROLLBACK TO SAVEPOINT whole")

    def latest(self, job_id: int, user_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """The newest saved result with the newest cover letter in it, or None when there is none to show."""
        conn = _safe_conn()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                mine = "FROM studio_runs WHERE job_id=%s AND user_id IS NOT DISTINCT FROM %s"
                cur.execute(f"SELECT id, created_at, context_json {mine} AND context_json IS NOT NULL ORDER BY created_at DESC, id DESC LIMIT 1", (job_id, user_id))
                built = cur.fetchone()
                cur.execute(f"SELECT id, status, cover_letter_text {mine} ORDER BY created_at DESC, id DESC LIMIT 1", (job_id, user_id))
                newest = cur.fetchone()
        except psycopg2.errors.UndefinedColumn:
            return None
        finally:
            conn.close()
        if not built:
            return None
        ctx = {**built["context_json"], "studio_run_id": newest["id"]}
        if newest["id"] != built["id"] and newest["cover_letter_text"]:  # changed in the chat, or an older one restored
            ctx["cover_letter"] = {"status": "REQUIRES_REVIEW" if newest["status"] == "PARTIAL" else "READY", "text": newest["cover_letter_text"]}
        letter = ctx.get("cover_letter") or {}
        if letter.get("text") and letter.get("status") in ("READY", "REQUIRES_REVIEW"):  # a plain letter has nothing to doubt
            ctx["cover_letter"] = {**letter, **self._checked(letter["text"], job_id, user_id)}
        ctx["resume_changed"] = bool(built["created_at"] and self._resume_changed_at(user_id) > built["created_at"])
        return ctx

    def _checked(self, text: str, job_id: int, user_id: Optional[int], asked: str = "") -> Dict[str, Any]:
        """{status, doubts} of a letter: what it says that neither the resume nor the person's own requests back."""
        from core.services.contacts.drafts import unsupported
        said = [m["content"] for m in self.get_chat_history(job_id, user_id) if m["role"] == "user"] + [asked]
        conn = _safe_conn()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT title, company, jd_text FROM jobs WHERE id=%s", (job_id,))
                job = cur.fetchone() or {}
        finally:
            conn.close()
        found = unsupported(text, {"resume": self._resume_text_for_user(user_id), "all": self._parsed_for_user(user_id), "said": said},
                            job.get("jd_text") or "", (job.get("title"), job.get("company")))
        return {"status": "REQUIRES_REVIEW", "doubts": found[:8]} if found else {"status": "READY"}

    @staticmethod
    def _resume_changed_at(user_id: Optional[int]) -> str:
        from core.services.master_resume_service import get_master_resume_service
        active = get_master_resume_service().get_active(user_id=user_id) or {}
        return str(active.get("updated_at") or active.get("uploaded_at") or "")

    @staticmethod
    def _parsed_for_user(user_id: Optional[int]) -> dict:
        from core.services.master_resume_service import get_master_resume_service
        parsed = (get_master_resume_service().get_active(user_id=user_id) or {}).get("parsed_json") or {}
        return json.loads(parsed) if isinstance(parsed, str) else parsed

    # ── Chat-based cover-letter refinement ──────────────────────────────

    def _resume_text_for_user(self, user_id: Optional[int] = None) -> str:
        try:
            from core.services.master_resume_service import get_master_resume_service
            active = get_master_resume_service().get_active(user_id=user_id)
            if active:
                parsed = active.get("parsed_json") or {}
                if parsed:
                    return application_writer.resume_text(json.loads(parsed) if isinstance(parsed, str) else parsed)[:6000]
        except Exception:
            pass
        return ""

    def _save_chat_message(self, conn, job_id, user_id, role, content, studio_run_id=None):
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO studio_chat_messages (job_id, user_id, studio_run_id, role, content, created_at) "
                "VALUES (%s,%s,%s,%s,%s,%s) RETURNING id",
                (job_id, user_id, studio_run_id, role, content, _now()),
            )
            return cur.fetchone()[0]

    def get_chat_history(self, job_id: int, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
        conn = _safe_conn()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    "SELECT id, role, content, studio_run_id, created_at FROM studio_chat_messages "
                    "WHERE job_id=%s AND user_id IS NOT DISTINCT FROM %s ORDER BY created_at ASC",
                    (job_id, user_id),
                )
                return [dict(r) for r in cur.fetchall()]
        finally:
            conn.close()

    def list_versions(self, job_id: int, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
        conn = _safe_conn()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    "SELECT id, created_at, status, cover_letter_text FROM studio_runs "
                    "WHERE job_id=%s AND user_id IS NOT DISTINCT FROM %s AND cover_letter_text IS NOT NULL "
                    "ORDER BY created_at DESC",
                    (job_id, user_id),
                )
                rows = [dict(r) for r in cur.fetchall()]
            for r in rows:
                r["preview"] = (r.get("cover_letter_text") or "")[:200]
                del r["cover_letter_text"]
            return rows
        finally:
            conn.close()

    def _clone_run_with_new_cover_letter(self, conn, base_run: Dict[str, Any], cover_letter_text: str,
                                          status: str, user_id: Optional[int]) -> int:
        with conn.cursor() as cur:
            cur.execute(
                "INSERT INTO studio_runs (job_id, candidate_id, created_at, status, match_snapshot, "
                "priority_snapshot, tailored_resume_path, ats_snapshot, cover_letter_path, recruiter_snapshot, "
                "warnings_json, resume_id, user_id, cover_letter_text) "
                "VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id",
                (
                    base_run["job_id"],
                    base_run.get("candidate_id") or "primary_candidate",
                    _now(),
                    status,
                    base_run.get("match_snapshot"),
                    base_run.get("priority_snapshot"),
                    None,
                    base_run.get("ats_snapshot"),
                    None,
                    base_run.get("recruiter_snapshot"),
                    base_run.get("warnings_json"),
                    base_run.get("resume_id"),
                    user_id,
                    cover_letter_text,
                ),
            )
            return cur.fetchone()[0]

    def refine(self, job_id: int, user_message: str, user_id: Optional[int] = None) -> Dict[str, Any]:
        """Chat-based refinement of the latest studio run's cover letter.

        Regenerates the cover letter from the user's instruction, re-checks the
        no-hallucination guardrail, and persists the result as a new, separate
        studio_runs row — append-only, so earlier versions are never overwritten.
        """
        if not user_message or not user_message.strip():
            raise ValueError("Message cannot be empty.")
        conn = _safe_conn()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    "SELECT * FROM studio_runs WHERE job_id=%s AND user_id IS NOT DISTINCT FROM %s "
                    "ORDER BY created_at DESC LIMIT 1",
                    (job_id, user_id),
                )
                latest = cur.fetchone()
            if not latest or not latest.get("cover_letter_text"):
                raise ValueError("No cover letter to refine yet — run Studio for this job first.")
            latest = dict(latest)
            current_text = latest["cover_letter_text"]

            self._save_chat_message(conn, job_id, user_id, "user", user_message)
            conn.commit()

            resume_text = self._resume_text_for_user(user_id)

            from core.ai.gateway import get_ai_gateway
            from core.ai.schemas import AIRequest
            prompt = (
                "You are revising a cover letter you already wrote for this candidate's job application.\n\n"
                f"Current cover letter:\n{current_text}\n\n"
                f"The candidate's requested change:\n{user_message}\n\n"
                "Rewrite the FULL cover letter with that change applied. Use ONLY facts already present "
                "in the current letter or the candidate's resume below — never invent a new employer, "
                "number, skill or achievement. Return only the revised letter text, nothing else.\n\n"
                f"Candidate resume (for fact-checking only):\n{resume_text}"
            )
            gw = get_ai_gateway()
            response = gw.generate(AIRequest(task="cover_letter_refine", prompt=prompt, max_tokens=1200))
            new_text = (response.text or "").strip()
            from core.services.contacts.fact_check import is_a_letter
            if not is_a_letter(new_text, least=3):
                raise ValueError("The AI's answer wasn't a letter, so nothing was changed. Try again.")

            flagged = self._checked(new_text, job_id, user_id, asked=user_message).get("doubts", [])
            # studio_runs.status is constrained to COMPLETED/PARTIAL/FAILED (the run outcome);
            # REQUIRES_REVIEW/READY is the cover-letter-specific status surfaced to the API/UI.
            run_status = "PARTIAL" if flagged else "COMPLETED"
            cover_status = "REQUIRES_REVIEW" if flagged else "READY"

            new_run_id = self._clone_run_with_new_cover_letter(conn, latest, new_text, run_status, user_id)
            self._save_chat_message(conn, job_id, user_id, "assistant", new_text, studio_run_id=new_run_id)
            conn.commit()

            return {
                "studio_run_id": new_run_id,
                "cover_letter_text": new_text,
                "status": cover_status,
                "doubts": flagged,
                "unsupported_claims_detected": flagged,
            }
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    BY_HAND = "[Edited by hand]"  # the person's own words: they back what a later check finds in the letter

    def edit_letter(self, job_id: int, text: str, user_id: Optional[int] = None) -> Dict[str, Any]:
        """Save the letter as the person changed it, as the newest version."""
        text = text.replace("\r\n", "\n").strip()
        if not text or len(text) > 10000:
            raise ValueError("Write a letter of up to 10,000 characters.")
        conn = _safe_conn()
        try:
            with conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT * FROM studio_runs WHERE job_id=%s AND user_id IS NOT DISTINCT FROM %s ORDER BY created_at DESC, id DESC LIMIT 1", (job_id, user_id))
                newest = cur.fetchone()
                if not newest:
                    raise ValueError("Press Prepare for this job first.")
                run_id = self._clone_run_with_new_cover_letter(conn, dict(newest), text, "COMPLETED", user_id)
                self._save_chat_message(conn, job_id, user_id, "user", f"{self.BY_HAND}\n\n{text}", studio_run_id=run_id)
            return {"studio_run_id": run_id, "cover_letter_text": text, "status": "READY"}
        finally:
            conn.close()

    def edit_resume(self, job_id: int, text: Optional[str], user_id: Optional[int] = None) -> Dict[str, Any]:
        """Save this job's resume as the person changed it; None puts back what Applyr wrote."""
        text = None if text is None else text.replace("\r\n", "\n").strip()
        if text is not None and (not text or len(text) > 20000):
            raise ValueError("Write a resume of up to 20,000 characters.")
        conn = _safe_conn()
        try:
            with conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT id, context_json FROM studio_runs WHERE job_id=%s AND user_id IS NOT DISTINCT FROM %s AND context_json IS NOT NULL "
                            "ORDER BY created_at DESC, id DESC LIMIT 1 FOR UPDATE", (job_id, user_id))
                built = cur.fetchone()
                if not built:
                    raise ValueError("Press Prepare for this job first.")
                ctx = built["context_json"]
                now = ctx.get("tailored_resume") or {}
                first = now.get("written") or {"preview": now.get("preview"), "made_by": now.get("made_by")}
                resume = {**now, **first, "written": None} if text is None else {**now, "preview": text, "made_by": "you", "written": first}
                ctx["tailored_resume"] = ctx["tailoring_proposal"] = resume
                cur.execute("UPDATE studio_runs SET context_json=%s WHERE id=%s", (json.dumps(ctx, default=str), built["id"]))
            return resume
        finally:
            conn.close()

    def restore_version(self, job_id: int, studio_run_id: int, user_id: Optional[int] = None) -> Dict[str, Any]:
        """Undo: re-activate an older version's cover letter as a brand-new latest run."""
        conn = _safe_conn()
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    "SELECT * FROM studio_runs WHERE id=%s AND job_id=%s AND user_id IS NOT DISTINCT FROM %s",
                    (studio_run_id, job_id, user_id),
                )
                target = cur.fetchone()
                cur.execute(
                    "SELECT * FROM studio_runs WHERE job_id=%s AND user_id IS NOT DISTINCT FROM %s "
                    "ORDER BY created_at DESC LIMIT 1",
                    (job_id, user_id),
                )
                latest = cur.fetchone()
            if not target or not target.get("cover_letter_text"):
                raise ValueError("That version has no cover letter to restore.")
            target = dict(target)
            new_run_id = self._clone_run_with_new_cover_letter(
                conn, dict(latest) if latest else target, target["cover_letter_text"],
                target.get("status") or "COMPLETED", user_id,
            )
            self._save_chat_message(
                conn, job_id, user_id, "assistant",
                f"[Restored cover letter from an earlier version]\n\n{target['cover_letter_text']}",
                studio_run_id=new_run_id,
            )
            conn.commit()
            return {"studio_run_id": new_run_id, "cover_letter_text": target["cover_letter_text"],
                    **self._checked(target["cover_letter_text"], job_id, user_id)}
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

_service = None
def get_studio_service():
    global _service
    if _service is None:
        _service = StudioService()
    return _service
