"""
Orchestrator — AutoApply AI
Wires all agents into a single pipeline:
  web_research_agent  -> find jobs
  pdf_qa_agent        -> parse uploaded JD PDFs
  resume_parser_agent -> parse resume + score fit
  job_application_agent -> tailor resume + cover letter
  email_drafting_agent  -> draft + send cold email

Two trigger modes:
  - Scheduled: scrapes job boards, processes all listings
  - Manual:    user uploads a JD PDF/text -> runs same pipeline on it
"""

import json
import logging
import os
import re
import sys
import time
import uuid
from datetime import datetime
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

# Path setup so agents are importable
ROOT = Path(__file__).parent.parent
sys.path.insert(0, str(ROOT))

from agents.resume_parser_agent   import ResumeParserAgent
from agents.job_application_agent import JobApplicationAgent
from agents.email_drafting_agent  import EmailDraftingAgent
from agents.recruiter_discovery_agent import RecruiterDiscoveryAgent

# Template-based email builder (primary path, fallback to LLM)
from email_module.email_templates import build_cold_email

# Error messages logged/persisted here can wrap a raw psycopg2 exception that
# embeds DATABASE_URL (password included) — redact before logging or storing.
from core.services.scheduler_service import _sanitize_error

# Reading company boards takes the most memory: a big one is many MB of text, several at a time.
# All of them need about 700 MB, which a 512 MB server does not have: it was killed a third of
# the way through. So the web server (Dockerfile.backend) reads fewer at once, and only the most
# useful ones; the scheduled runs, on GitHub's machines, read every one.
BOARD_WORKERS = int(os.getenv("DISCOVERY_BOARD_WORKERS", "8"))
BOARDS_PER_RUN = int(os.getenv("DISCOVERY_BOARDS_PER_RUN", "0"))  # 0 = all


def _is_board(src) -> bool:
    return (getattr(src, "source_type", "") or "") == "ats"


def _choose_boards(sources, limit: int) -> list:
    """`sources` with at most `limit` company boards: those with jobs that fit last time, then the longest unread."""
    boards = [s for s in sources if _is_board(s)]
    if limit <= 0 or len(boards) <= limit:
        return list(sources)
    best = sorted(boards, key=lambda s: (-(getattr(s, "last_job_count", 0) or 0), getattr(s, "last_run_at", None) or ""))
    keep = {s.id for s in best[:limit]}
    return [s for s in sources if not _is_board(s) or s.id in keep]


def _give_memory_back() -> None:
    """Python and Linux keep freed memory for later; a small server needs it now."""
    import gc
    gc.collect()
    try:
        import ctypes
        ctypes.CDLL("libc.so.6").malloc_trim(0)
    except (OSError, AttributeError):
        pass  # not Linux with glibc


def _prefetch_boards(sources, profile, resume_data, on_read=None) -> dict:
    """Fetch every company-board (ats) source in parallel: {source id: (result, ms, error)}."""
    from concurrent.futures import ThreadPoolExecutor
    from core.services.job_source_adapters import dispatch_with_policy
    boards = [s for s in sources if _is_board(s)]
    if len(boards) < 2:
        return {}

    def one(src):
        t = time.time()
        try:
            return src.id, (dispatch_with_policy(src, profile, resume_data), (time.time() - t) * 1000, None)
        except Exception as e:  # raised again in the loop, which logs it as that source's failure
            return src.id, (None, (time.time() - t) * 1000, e)

    with ThreadPoolExecutor(max_workers=BOARD_WORKERS) as ex:
        out = {}
        for n, (src_id, result) in enumerate(ex.map(one, boards), 1):
            out[src_id] = result
            if n % 25 == 0 or n == len(boards):
                _give_memory_back()
            if on_read and (n % 50 == 0 or n == len(boards)):
                on_read(n, len(boards))
        return out

logger = logging.getLogger(__name__)


def reconcile_source_new_duplicates(per_source, all_listings, new_listings, svc=None):
    """Attribute persisted rows back to their contributing sources (additive).

    Semantics (existing terminology, meanings unchanged):
      jobs_found: per-source adapter-extracted candidates (pre-gate).
      gate_eligible / normalized / jobs_normalized: gate survivors (JOB+UNDETERMINED).
      jobs_duplicate (source): gate survivors of this source that produced NO
        new persisted row (already in DB, or collapsed as a same-run repeat).
      jobs_new (source): gate survivors of this source that produced a
        persisted row. A canonical observed by several sources counts as new
        for the FIRST contributing source only (per_source order); the others
        count it as duplicate.
      jobs_inserted (run): rows persisted this run == sum(source jobs_new).

    Invariants: per source, jobs_new + jobs_duplicate == jobs_normalized;
    across sources, sum(jobs_new) == len(new_listings) == jobs_inserted.
    Mutates the per-source res dicts in place; when svc is given, refreshes
    each source's job_source_runs row via finish_source_run(run_row_id, res)
    so the counts survive finalization. Dedup/insert behavior untouched.
    """
    try:
        surviving = set()
        for j in new_listings or []:
            try:
                u = j.get("url") if isinstance(j, dict) else None
            except Exception:
                u = None
            if u:
                surviving.add(u)
        remaining = set(surviving)
        for res in per_source or []:
            try:
                sid = res.get("source_id") if isinstance(res, dict) else None
                src_urls = [j.get("url") for j in (all_listings or [])
                            if isinstance(j, dict) and j.get("_source_id") == sid and j.get("url")]
            except Exception:
                src_urls = []
            new_here = 0
            for u in src_urls:
                if u in remaining:
                    new_here += 1
                    remaining.discard(u)
            try:
                if isinstance(res, dict):
                    res["jobs_new"] = new_here
                    res["jobs_duplicate"] = len(src_urls) - new_here
                    res["duplicate_count"] = res["jobs_duplicate"]
            except Exception:
                pass
            if svc is not None:
                try:
                    rid = res.get("run_row_id") if isinstance(res, dict) else None
                    if rid:
                        svc.finish_source_run(rid, res)
                except Exception:
                    pass
    except Exception:
        pass
    return per_source


class Orchestrator:
    """Main pipeline orchestrator - coordinates all agents."""
    user_id = None  # the account this run is for; set in __init__

    def __init__(self, run_id=None, event_callback=None):
        self.run_id = run_id or str(uuid.uuid4())[:8]
        self.event_callback = event_callback

        # Config from .env
        self.profile_path      = os.getenv("PROFILE_PATH",        str(ROOT / "profile.json"))
        self.master_resume_pdf = os.getenv("MASTER_RESUME_PDF",   str(ROOT / "resume/master_resume.pdf"))
        self.log_dir           = os.getenv("LOG_DIR",             str(ROOT / "logs"))
        self.auto_apply        = os.getenv("AUTO_APPLY",  "false").lower() == "true"
        self.dry_run           = os.getenv("DRY_RUN",     "true").lower()  == "true"
        self.min_fit_score     = int(os.getenv("MIN_FIT_SCORE",   "50"))
        self.max_per_day       = int(os.getenv("MAX_APPLICATIONS_PER_DAY", "20"))
        self.max_per_run       = int(os.getenv("MAX_EMAILS_PER_RUN", "10"))
        self.min_resume_confidence = int(os.getenv("MIN_RESUME_CONFIDENCE", "70"))

        Path(self.log_dir).mkdir(parents=True, exist_ok=True)

        from core.ai import keys as ai_keys
        from core.services import profile_store
        # Load profile
        self.user_id = ai_keys.current_user()
        self.profile = profile_store.load(self.user_id)

        logger.info(f"[orchestrator] Profile loaded: "
                    f"{self.profile.get('personal', {}).get('name', 'Unknown')}")

        # Resume parsing with blocking logic — DB active is authoritative (011).
        # Legacy master_resume.* existence alone never means active when DB says NONE.
        self.parsed_resume = None
        self.resume_blocked = False
        self.resume_block_reason = None
        self.active_resume_path = None
        saved_parse = None
        try:
            from core.services.master_resume_service import get_master_resume_service
            _active = get_master_resume_service().get_active()
        except Exception:
            _active = None
        # _active is None when no active row (or legacy fallback with no data).
        # When resumes table has never been used, _active may be legacy resume_data fallback;
        # otherwise None means NONE even if stale legacy file exists.
        if _active and _active.get("status") == "READY":
            _sp = _active.get("stored_path")
            # Prefer versioned stored_path (authoritative). Never silently pick stale legacy V1.
            _cand = None
            if _sp:
                try:
                    from pathlib import Path as _P
                    _pp = _P(_sp)
                    if _pp.exists():
                        _cand = str(_pp)
                except Exception:
                    _cand = None
            if not _cand and _active.get("legacy"):
                # Pre-migration legacy row has no versioned file; legacy pointer is compatibility
                if os.path.exists(self.master_resume_pdf):
                    _cand = self.master_resume_pdf
            if _cand:
                self.active_resume_path = _cand
                self.master_resume_pdf = _cand
            else:
                # Active exists but versioned file missing: real storage problem, do not use stale file
                self.active_resume_path = None
                if self.user_id is not None and _active.get("parsed_json"):
                    # The host has no permanent disk (and scheduled runs start on a clean
                    # machine), so use what was read from the file when it was uploaded.
                    saved_parse = _active["parsed_json"]
                elif _sp:
                    self.resume_blocked = True
                    self.resume_block_reason = (
                        f"Active master resume file missing at { _sp }. Re-upload the resume."
                    )
                    logger.error(f"[orchestrator] BLOCKED: {self.resume_block_reason}")
        else:
            self.active_resume_path = None

        if self.active_resume_path is None and _active is None:
            # Check if resumes table exists: if it does (post-011), DB NONE wins over stale file.
            # If table missing (pre-migration), fall back to legacy file check for backward compat.
            _has_table = True
            try:
                from core.services.master_resume_service import _conn as _mconn, _has_resumes_table
                _c = _mconn()
                try:
                    _has_table = _has_resumes_table(_c)
                finally:
                    try:
                        _c.close()
                    except Exception:
                        pass
            except Exception:
                _has_table = False
            if _has_table:
                self.resume_blocked = True
                self.resume_block_reason = (
                    "No active master resume. Upload a resume before running the pipeline."
                )
                logger.error(f"[orchestrator] BLOCKED: {self.resume_block_reason}")

        if self.resume_blocked:
            pass
        elif saved_parse is None and not os.path.exists(self.master_resume_pdf):
            self.resume_blocked = True
            self.resume_block_reason = (
                f"No resume found at {self.master_resume_pdf}. "
                "Upload a resume before running the pipeline."
            )
            logger.error(f"[orchestrator] BLOCKED: {self.resume_block_reason}")
        else:
            try:
                if saved_parse is not None:
                    from core.models import Resume
                    parsed = Resume(**saved_parse)
                else:
                    parsed = ResumeParserAgent().parse_file(self.master_resume_pdf)
                self.parsed_resume = parsed

                # Extract key metrics
                confidence = parsed.confidence
                has_name = bool(parsed.name)
                has_skills = bool(parsed.skills and len(parsed.skills) > 0)
                has_experience = bool(parsed.experience and len(parsed.experience) > 0)
                has_projects = bool(parsed.projects and len(parsed.projects) > 0)

                # Check all blocking conditions
                missing_critical = []
                if not has_name:
                    missing_critical.append("name")
                if not has_skills:
                    missing_critical.append("skills")
                if not (has_experience or has_projects):  # a fresher has projects, and no jobs yet
                    missing_critical.append("work experience or projects")

                if confidence < self.min_resume_confidence or missing_critical:
                    self.resume_blocked = True
                    self.resume_block_reason = (
                        f"Resume parsing confidence is {confidence}% "
                        f"(minimum required: {self.min_resume_confidence}%). "
                        f"Missing or insufficient: {', '.join(missing_critical) or 'confidence too low'}.\n"
                        "Please upload a DOCX or text-based (not scanned-image) PDF resume with:\n"
                        "  • Your name and contact information\n"
                        "  • At least 5 skills\n"
                        "  • Work experience, internships or projects"
                    )
                    logger.error(f"[orchestrator] BLOCKED: {self.resume_block_reason}")
                else:
                    logger.info(
                        f"[orchestrator] Resume parsed successfully — "
                        f"confidence {confidence}%, name={parsed.name}, "
                        f"{len(parsed.skills)} skills, {len(parsed.experience)} experience entries, "
                        f"{len(parsed.projects)} projects"
                    )

            except Exception as e:
                self.resume_blocked = True
                self.resume_block_reason = (
                    f"Resume parsing failed: {e}\n"
                    "Please upload a DOCX or ATS-friendly text-based PDF."
                )
                logger.error(f"[orchestrator] BLOCKED: {self.resume_block_reason}", exc_info=True)

        # Init agents (only if resume is OK)
        if not self.resume_blocked:
            self.job_agent   = JobApplicationAgent()
            if self.user_id is not None:
                # File names are company_role_date, so two people's would overwrite each other.
                for attr in ("tailored_dir", "cover_letter_dir"):
                    own = os.path.join(getattr(self.job_agent, attr), f"user_{self.user_id}")
                    Path(own).mkdir(parents=True, exist_ok=True)
                    setattr(self.job_agent, attr, own)
            self.email_agent = EmailDraftingAgent()
            self.recruiter_agent = RecruiterDiscoveryAgent()

        # Runtime counters — authoritative run contract
        self.results = {
            "run_id":               self.run_id,
            "triggered_by":         None,
            "started_at":           None,
            "completed_at":         None,
            "finished_at":          None,  # alias for backward compat
            "jobs_found":           0,
            "jobs_inserted":        0,
            "jobs_duplicate":       0,
            "non_job_filtered":     0,
            "jobs_rejected":        0,
            "jobs_filtered":        0,
            "good_matches":         0,
            "applications_drafted": 0,
            "jobs_applied":         0,
            "applications_submitted": 0,
            "emails_drafted":       0,
            "emails_sent":          0,
            "skipped":              0,
            "basic_scored":         0,  # jobs scored by simple rules because AI was unavailable
            "errors":               [],
            "status":               "pending",  # SUCCESS/SUCCESS_EMPTY/SUCCESS_WITH_FALLBACK/FAILED_*
            "applications":         [],
            "fallback_used":        False,
            "failure_category":     None,
            "retryable":            False,
        }

    def _emit(self, step: str, msg: str, agent="orchestrator", status="running", **extra):
        if getattr(self, "_quiet_sources", False) and step in ("source_start", "source_done"):
            return  # company boards get one summary line instead (see _step_discover)
        # How far along the run is: a step that doesn't say keeps the last answer, and it never goes back.
        self._pct = max(getattr(self, "_pct", 0), int(extra.pop("pct", 0)))
        if self.event_callback:
            self.event_callback(self.run_id, step, msg, agent=agent, status=status, pct=self._pct, **extra)

    # Public: main entry point
    def run_full_pipeline(self, triggered_by="scheduled",
                          job_text=None, job_file=None):
        self.results["triggered_by"] = triggered_by
        self.results["started_at"]   = datetime.now().isoformat()
        self.results["status"]       = "running"

        logger.info(f"\n{'='*60}")
        logger.info(f"[orchestrator] Pipeline START -- trigger: {triggered_by}")
        logger.info(f"[orchestrator] dry_run={self.dry_run}  "
                    f"auto_apply={self.auto_apply}  "
                    f"min_fit_score={self.min_fit_score}")
        logger.info(f"{'='*60}")

        # HARD BLOCK: resume parsing failed or confidence too low
        if self.resume_blocked:
            logger.error(f"[orchestrator] Pipeline BLOCKED — not running. Reason: {self.resume_block_reason}")
            self.results["status"] = "blocked"
            self.results["errors"] = [self.resume_block_reason]
            self.results["finished_at"] = datetime.now().isoformat()
            return self.results

        try:
            # STEP 1: get job listings
            self._emit("discover", "Searching for jobs", agent="web_research", pct=4)
            job_listings = self._step_discover(triggered_by, job_text, job_file)
            self.results["jobs_found"] = len(job_listings)
            # Full gate-survivor list (with per-source _source_id tags) for later
            # source-level new/duplicate reconciliation; job_listings is reassigned
            # to batch representatives below, so snapshot before grouping.
            all_gate_survivors = list(job_listings)

            if not job_listings:
                logger.warning("[orchestrator] No jobs found -- pipeline ending early")
                self._emit("dedup", "No jobs found at any source this time", status="done", pct=95)
                self.results["status"] = "completed_empty"
                self.results["jobs_inserted"] = 0
                self.results["jobs_duplicate"] = 0
                self.results["jobs_rejected"] = len(job_listings)
                return self._finalise()

            # Batch cross-host grouping: same underlying job from different hosts in same run -> one canonical with multiple attributions (host not primary)
            # Preserve distinct requisitions (different levels/locations/stable IDs) as separate
            try:
                from core.services.canonical_identity_service import get_canonical_identity_service
                _batch_resolver = get_canonical_identity_service()
                _grouped: dict[str, dict] = {}
                _batch_extra: dict[str, list[dict]] = {}
                _representatives: list[dict] = []
                for j in job_listings:
                    from core.services.job_canonical_service import _normalize_company, normalize_title, _normalize_location
                    from core.services.canonical_identity_service import _extract_stable_id, _normalize_type
                    company_n = _normalize_company(j.get("company"))
                    title_n = " ".join(normalize_title(j.get("title") or "").lower().split())
                    loc_n = _normalize_location(j.get("location"))
                    type_n = _normalize_type(j.get("type"))
                    stable = _extract_stable_id(j.get("url"), j.get("source")) or ""
                    batch_key = f"{company_n}|{title_n}|{loc_n}|{type_n}|{stable}"
                    if batch_key in _grouped:
                        _batch_extra.setdefault(batch_key, []).append(j)
                    else:
                        # Check via resolver for near-matches that differ only by stable/description? Use resolver for T1/T2 with existing batch cands
                        # For batch, we consider same composite without stable as same, but stable difference already in key, so this is new
                        _grouped[batch_key] = j
                        _representatives.append(j)
                # Replace job_listings with representatives for DB dedup, keep extra for post-insert attribution
                self._batch_extra_attributions = _batch_extra
                self._batch_grouped = _grouped
                job_listings = _representatives
                if _batch_extra:
                    logger.info(f"[orchestrator] Batch grouping: {len(_representatives)} canonical representatives from batch, {sum(len(v) for v in _batch_extra.values())} extra source observations (host not primary)")
            except Exception as e:
                logger.warning(f"[orchestrator] batch grouping failed: {_sanitize_error(str(e))}")
                self._batch_extra_attributions = {}
                self._batch_grouped = {}

            # STEP 2: deduplicate against DB
            self._emit("dedup", f"Found {len(job_listings):,} jobs; removing the ones you already have", agent="orchestrator", pct=54)
            new_listings = self._deduplicate(job_listings)
            self.results["jobs_filtered"] = len(new_listings)
            self.results["jobs_inserted"] = len(new_listings)
            self.results["jobs_duplicate"] = len(job_listings) - len(new_listings)
            logger.info(f"[orchestrator] {len(new_listings)} new jobs after dedup "
                        f"({len(job_listings) - len(new_listings)} already seen)")
            # 33.1 Additive attribution for duplicates already in DB (no new canonical)
            try:
                from core.services.job_attribution_service import get_attribution_service
                attr = get_attribution_service()
                # Duplicates are those not in new_listings (by url)
                new_urls = {j.get("url") for j in new_listings}
                seen_items = []
                for j in job_listings:
                    if j.get("url") in new_urls:
                        continue
                    # Already seen URL -> record observation for existing canonical
                    if j.get("_source_id"):
                        try:
                            from core.services.job_canonical_service import compute_canonical_id
                            cid = compute_canonical_id(j.get("title"), j.get("company"), j.get("location"), j.get("url"))
                        except Exception:
                            cid = None
                        seen_items.append(dict(
                            source_id=j.get("_source_id"), source_name=j.get("_source_name") or j.get("_source_host") or "Unknown",
                            host=j.get("_source_host") or "unknown", mode=j.get("_source_mode") or "SEARCH",
                            adapter=j.get("_source_adapter") or "SearchAdapter", source_url=j.get("url") or "",
                            job_url=j.get("url"), canonical_id=cid, title=j.get("title"), company=j.get("company"), location=j.get("location"),
                        ))
                # One batch for all repeat jobs (per-job calls took minutes on Neon).
                attr.record_observations(seen_items)
            except Exception as e:
                logger.warning(f"[orchestrator] attribution (duplicates) failed: {_sanitize_error(str(e))}")

            # 33.2 Source-level new/duplicate reconciliation (additive, no recall change):
            # attribute each surviving canonical to its first contributing source
            # so per-source jobs_new/jobs_duplicate reconcile with run-level
            # jobs_inserted, and refresh the persisted source-run rows.
            try:
                from core.services.job_source_service import get_job_source_service as _gsvc2
                _svc2 = _gsvc2()
                from contextlib import nullcontext as _nc
                with getattr(_svc2, "deferred_logs", _nc)():  # one batched write, not one round trip per source
                    reconcile_source_new_duplicates(self.results.get("sources") or [],
                                                    all_gate_survivors, new_listings, _svc2)
            except Exception as e:
                logger.warning(f"[orchestrator] source new/dup reconciliation failed: {_sanitize_error(str(e))}")

            # STEP 3: process each job — best matches first, and at most
            # MAX_JOBS_SCORED_PER_RUN AI fit-score calls per run.
            applied_count = 0
            rejected = 0
            max_scored = int(os.getenv("MAX_JOBS_SCORED_PER_RUN", "150"))
            # PRD R7 rules (fresher / India / role / work authorisation) cost nothing, so they
            # run on every new job first. Jobs they turn down are saved together with their
            # reasons; only the rest count toward the scoring cap. Before this, 140 of 150
            # slots went to rule rejections and most new jobs waited for later runs.
            candidates = self._save_rule_rejections(new_listings)
            rejected += len(new_listings) - len(candidates)
            # The rest are saved now, unscored, so they show on the Jobs page a few
            # minutes into the run instead of after ~20 minutes of AI scoring. Scoring
            # then fills them in; jobs past the cap wait, saved, for the next run.
            self._save_unscored(candidates)
            if not (job_text or job_file):  # a pasted or uploaded job is scored on its own
                candidates = self._with_backlog(candidates)
            try:
                from core.services.relevance import prioritise
                from db.db_client import get_db as _gdb
                try:
                    _rd = _gdb().get_resume_data()
                except Exception:
                    _rd = None
                candidates = prioritise(candidates, self.profile, _rd)
            except Exception as e:
                logger.warning(f"[orchestrator] prioritise failed, keeping source order: {_sanitize_error(str(e))}")
            if candidates:
                self._emit("scoring", f"Scoring the best {min(len(candidates), max_scored)} of "
                           f"{len(candidates)} unscored jobs", agent="fit_scorer", pct=62)
            scored, to_score = 0, min(len(candidates), max_scored)
            for job in candidates:
                if scored >= max_scored:
                    logger.info(f"[orchestrator] Hit MAX_JOBS_SCORED_PER_RUN={max_scored}; "
                                f"{len(candidates) - max_scored} saved jobs wait for the next run's scoring")
                    self.results["jobs_deferred"] = len(candidates) - max_scored
                    break
                self._pct = max(getattr(self, "_pct", 0), 62 + 28 * scored // max(to_score, 1))
                scored += 1
                # The email limits stop drafting, never scoring: good jobs past them still get a score.
                draft = applied_count < self.max_per_run and self._daily_count() < self.max_per_day
                good = self.results["good_matches"]
                if self._step_process_job(job, draft=draft):
                    applied_count += 1
                elif self.results["good_matches"] == good:
                    rejected += 1

            self.results["jobs_applied"] = applied_count
            self.results["jobs_rejected"] = rejected
            # Batch extra attributions: same job from different hosts in same run -> one canonical, multiple sources (host not primary)
            try:
                _extra = getattr(self, "_batch_extra_attributions", {}) or {}
                if _extra:
                    from core.services.job_attribution_service import get_attribution_service
                    from core.services.job_canonical_service import compute_canonical_id
                    attr2 = get_attribution_service()
                    _items = []
                    for _k, _extras in _extra.items():
                        for _ej in _extras:
                            if not _ej.get("_source_id"):
                                continue
                            try:
                                _cid = compute_canonical_id(_ej.get("title"), _ej.get("company"), _ej.get("location"), _ej.get("url"))
                            except Exception:
                                _cid = None
                            _items.append(dict(
                                source_id=_ej.get("_source_id"), source_name=_ej.get("_source_name") or _ej.get("_source_host") or "Unknown",
                                host=_ej.get("_source_host") or "unknown", mode=_ej.get("_source_mode") or "SEARCH",
                                adapter=_ej.get("_source_adapter") or "SearchAdapter", source_url=_ej.get("url") or "",
                                job_url=_ej.get("url"), canonical_id=_cid, title=_ej.get("title"), company=_ej.get("company"), location=_ej.get("location"),
                            ))
                    attr2.record_observations(_items)
                    logger.info(f"[orchestrator] Batch extra attributions recorded: {sum(len(v) for v in _extra.values())}")
            except Exception as e:
                logger.warning(f"[orchestrator] batch extra attribution failed: {_sanitize_error(str(e))}")
            if not (job_text or job_file):
                from core.services import funded_startups, my_jobs
                my_jobs.check(wait=True)  # contacts are looked up for jobs that fit
                from core.services.contacts import auto
                self._emit("contacts", "Reading news of startups that just raised money", agent="outreach", pct=91)
                self.results["startups_funded"] = funded_startups.after_run()
                self.results["contacts_found"] = auto.after_run(
                    self.user_id, lambda text: self._emit("contacts", text, agent="outreach"))
            # Determine final status with fallback distinction
            if self.results["fallback_used"]:
                self.results["status"] = "completed_with_fallback" if applied_count>0 or len(new_listings)>0 else "completed_empty"
                # Keep empty distinction for UI
                if len(new_listings)==0:
                    self.results["status"] = "completed_empty"
            else:
                self.results["status"] = "completed" if len(new_listings)>0 else "completed_empty"

        except Exception as e:
            logger.error(f"[orchestrator] Pipeline error: {_sanitize_error(str(e))}", exc_info=True)
            self.results["status"] = "failed"
            self.results["errors"].append(_sanitize_error(str(e)))

        return self._finalise()

    # Step 1: discover jobs
    def _step_discover(self, triggered_by, job_text, job_file):
        # Manual: uploaded PDF
        if job_file and os.path.exists(job_file):
            logger.info(f"[orchestrator] Manual trigger -- PDF: {job_file}")
            try:
                from agents.pdf_qa_agent import extract_jd_info
                job = extract_jd_info(job_file)
                return [self._theirs(job)] if job.get("title") else []
            except Exception as e:
                logger.error(f"[orchestrator] PDF extraction failed: {_sanitize_error(str(e))}")
                self.results["errors"].append(f"PDF extraction: {e}")
                return []

        # Manual: pasted text
        if job_text:
            logger.info("[orchestrator] Manual trigger -- pasted JD text")
            return [self._theirs(self._text_to_job_dict(job_text))]

        # Scheduled: multi-source independent discovery (source-aware policy + truthful mode)
        logger.info("[orchestrator] Scheduled trigger -- independent per-source discovery (policy-aware)")
        try:
            from core.services.job_source_service import get_job_source_service
            from core.services.job_source_adapters import dispatch_with_policy
            from db.db_client import get_db as _get_db
            resume_data = None
            try:
                resume_data = _get_db().get_resume_data()
            except Exception as e:
                logger.warning(f"[orchestrator] Failed to get resume data: {_sanitize_error(str(e))}")
            if resume_data:
                roles = resume_data.get("roles_json", []) or resume_data.get("roles", [])
                skills = resume_data.get("skills_json", []) or resume_data.get("skills", [])
                logger.info(f"[orchestrator] Resume-driven search — roles: {roles[:4]}, skills: {skills[:8]}")
            else:
                logger.info("[orchestrator] No resume data — using profile.json target_roles")

            svc = get_job_source_service()
            sources = svc.list_enabled()
            # No registry yet (cold DB) -> fallback to single web_research_graph but per-source contract
            if not sources:
                logger.warning("[orchestrator] No enabled job sources — seeding built-ins")
                svc._seed_builtins()
                sources = svc.list_enabled()

            all_listings: list[dict] = []
            per_source: list[dict] = []
            run_id = self.run_id
            # PRD phase 4: company job boards (500+) are plain API reads, so they are
            # fetched side by side first; the loop below then logs and saves each one.
            every_board = sum(map(_is_board, sources))
            sources = _choose_boards(sources, BOARDS_PER_RUN)
            if (reading := sum(map(_is_board, sources))) < every_board:
                self._emit("source_start", f"Reading the {reading} most useful of {every_board} company job boards; scheduled runs read them all",
                           agent="web_research", pct=4)
            prefetched = _prefetch_boards(
                sources, self.profile, resume_data,
                lambda n, total: self._emit("source_start", f"Read {n} of {total} company job boards",
                                            agent="web_research", pct=4 + 16 * n // total))

            def _one_source(src):  # logs one source's result; company boards run side by side below
                t0 = time.time()
                # Determine policy actual adapter for run log (fallback to source.adapter if policy not yet loaded)
                _policy_adapter = getattr(src, "adapter", "SearchAdapter")
                try:
                    # Use primary_mode to choose adapter for logging
                    _pm = getattr(src, "primary_mode", None)
                    if _pm:
                        from core.services.job_source_adapters import _mode_to_adapter
                        _policy_adapter = _mode_to_adapter(_pm)
                except Exception:
                    pass
                rid = None
                try:
                    rid = svc.start_source_run(run_id, src.id, _policy_adapter)
                except Exception:
                    rid = None
                try:
                    # dispatch_with_policy now returns 8 values with provider_raw_count + provider_attempts (backward compat for 6/7)
                    _pre = prefetched.pop(src.id, None)
                    if _pre is not None:
                        _dp, _pre_ms, _pre_err = _pre
                        t0 = time.time() - _pre_ms / 1000.0  # duration below = the board's own fetch time
                        if _pre_err is not None:
                            raise _pre_err
                    else:
                        _dp = dispatch_with_policy(src, self.profile, resume_data)
                    provider_attempts: list[dict] = []
                    if isinstance(_dp, tuple) and len(_dp) == 8:
                        jobs, cat, err, actual_mode, fallback_used, primary_failure, provider_raw_count, provider_attempts = _dp  # type: ignore
                    elif isinstance(_dp, tuple) and len(_dp) == 7:
                        jobs, cat, err, actual_mode, fallback_used, primary_failure, provider_raw_count = _dp  # type: ignore
                        provider_attempts = []
                    elif isinstance(_dp, tuple) and len(_dp) == 6:
                        jobs, cat, err, actual_mode, fallback_used, primary_failure = _dp  # type: ignore
                        provider_raw_count = len(jobs) if cat in ("SUCCESS", "NO_RESULTS") else 0
                        provider_attempts = []
                    else:
                        jobs, cat, err, actual_mode, fallback_used, primary_failure, provider_raw_count, provider_attempts = [], "UNKNOWN", "Invalid dispatch result", "UNKNOWN", False, None, 0, []
                    duration = int((time.time() - t0) * 1000)
                    # Normalize cat — preserve new taxonomy without collapsing to UNKNOWN
                    # New categories: SUCCESS, NO_RESULTS, FILTERED, RATE_LIMITED, TIMEOUT, AUTH, PROVIDER_ERROR, UNKNOWN (plus legacy)
                    if cat not in ("SUCCESS", "NO_RESULTS", "FILTERED", "TIMEOUT", "HTTP_ERROR", "BLOCKED",
                                   "ROBOTS_DISALLOWED", "AUTH", "AUTH_REQUIRED", "PAYMENT_REQUIRED", "PARSER_ERROR",
                                   "SCHEMA_CHANGED", "RATE_LIMITED", "UNSUPPORTED", "UNSUPPORTED_SOURCE", "NETWORK", "NETWORK_ERROR", "PROVIDER_ERROR", "UNKNOWN"):
                        cat = "UNKNOWN" if err else ("SUCCESS" if jobs else "NO_RESULTS")
                    status = "success" if cat in ("SUCCESS", "NO_RESULTS", "FILTERED") else "failed"
                    if not jobs and cat == "SUCCESS":
                        cat = "NO_RESULTS"
                    # Map actual_mode to adapter truthfully
                    from core.services.job_source_adapters import _mode_to_adapter as _m2a
                    actual_adapter = _m2a(actual_mode)
                    # Site-mismatch + SEARCH attribution observability (SEARCH only, do NOT drop)
                    # Compare source.host vs each extracted job.url hostname safely
                    # Classification: SOURCE_NATIVE (same host or subdomain), ALTERNATE_SOURCE_DOMAIN (verified alternate), EXTERNAL_RESULT
                    site_mismatch_count = 0
                    site_mismatch_examples: list[dict] = []
                    # Attribution counts for this source run
                    source_native_count = 0
                    alternate_domain_count = 0
                    external_result_count = 0
                    # Minimal verified alternate hosts (Built In family city sites) — deterministic, not invented dozens
                    _ALLOWED_ALTERNATE = {
                        "builtin.com": {"builtinla.com", "builtinaustin.com", "builtinboston.com", "builtinnyc.com", "builtinsf.com", "builtinseattle.com", "builtinchicago.com", "builtincolorado.com"},
                    }
                    try:
                        from urllib.parse import urlparse as _up
                        def _belongs(job_host: str, src_host: str) -> bool:
                            j = (job_host or "").lower().strip()
                            s = (src_host or "").lower().strip()
                            if not j or not s:
                                return True  # unknown -> treat as not mismatched to avoid false positives
                            if j.startswith("www."):
                                j = j[4:]
                            if s.startswith("www."):
                                s = s[4:]
                            if j == s:
                                return True
                            # legitimate subdomain: foo.source.com belongs to source.com
                            if j.endswith("." + s):
                                return True
                            return False
                        def _classify(job_host: str, src_host: str) -> str:
                            j = (job_host or "").lower().strip()
                            s = (src_host or "").lower().strip()
                            if j.startswith("www."):
                                j = j[4:]
                            if s.startswith("www."):
                                s = s[4:]
                            if _belongs(j, s):
                                return "SOURCE_NATIVE"
                            # Check alternate family
                            alts = _ALLOWED_ALTERNATE.get(s, set())
                            if j in alts or j.replace("www.", "") in alts:
                                return "ALTERNATE_SOURCE_DOMAIN"
                            return "EXTERNAL_RESULT"
                        src_host_norm = (src.host or "").lower()
                        # Only for SEARCH sources per spec; other adapters have host-specific URLs already filtered
                        if actual_mode == "SEARCH":
                            for _j in jobs:
                                _u = str(_j.get("url") or "")
                                try:
                                    _jh = (_up(_u).netloc or "").lower().split(":")[0]
                                    if _jh.startswith("www."):
                                        _jh = _jh[4:]
                                except Exception:
                                    _jh = ""
                                # Only evaluate when job has http URL; skip manual/fallback URLs
                                if _u and _u.lower().startswith("http") and _jh:
                                    cls = _classify(_jh, src_host_norm)
                                    if cls == "SOURCE_NATIVE":
                                        source_native_count += 1
                                    elif cls == "ALTERNATE_SOURCE_DOMAIN":
                                        alternate_domain_count += 1
                                    else:
                                        external_result_count += 1
                                    if cls != "SOURCE_NATIVE":
                                        site_mismatch_count += 1
                                        if len(site_mismatch_examples) < 3:
                                            site_mismatch_examples.append({"title": str(_j.get("title") or "")[:80], "url": _u[:200], "host": _jh, "classification": cls})
                                else:
                                    # non-http or empty URL -> not counted as mismatch but also not classified
                                    pass
                        else:
                            site_mismatch_count = 0
                            site_mismatch_examples = []
                            source_native_count = len(jobs) if jobs else 0
                            alternate_domain_count = 0
                            external_result_count = 0
                    except Exception:
                        site_mismatch_count = 0
                        site_mismatch_examples = []
                        source_native_count = 0
                        alternate_domain_count = 0
                        external_result_count = 0
                    # Pre-storage gate: exclude clear non-job pages (listing indexes,
                    # team/tag/article pages) BEFORE canonical ID / DB insert.
                    # jobs_found = LLM extracted count (preserve meaning for backward compat)
                    # provider_raw_count = raw provider count (Tavily raw for SEARCH)
                    # jobs_normalized = gate survivors (JOB + UNDETERMINED); non_job_filtered is new.
                    from core.services.job_listing_gate import filter_listings
                    passing, nonjob = filter_listings(jobs)
                    for _nj, _reason in nonjob:
                        logger.info(f"[orchestrator] filtered non-job from {src.host}: {_reason} :: {str(_nj.get('title'))[:60]!r}")
                    # If gate filtered everything and original cat was SUCCESS, keep SUCCESS but note filtered count
                    # Do not invent FILTERED category here unless all filtered and no other error — keep cat as SUCCESS per backward compat
                    llm_extracted_count = len(jobs)
                    # provider_raw_count already captured; for non-SEARCH adapters it equals llm_extracted_count
                    # Sanitize provider_attempts for telemetry (no secrets, bounded)
                    _prov_hist = []
                    try:
                        for pa in (provider_attempts or [])[:6]:
                            _prov_hist.append({
                                "provider": str(pa.get("provider") or "")[:20],
                                "attempts": int(pa.get("attempts") or 0),
                                "final_category": str(pa.get("final_category") or "")[:20],
                            })
                    except Exception:
                        _prov_hist = []
                    res = {
                        "source_id": src.id,
                        "run_row_id": rid,
                        "status": status,
                        "adapter": actual_adapter,
                        "mode": actual_mode,
                        "primary_mode": getattr(src, "primary_mode", actual_mode),
                        "source_role": getattr(src, "source_role", "UNKNOWN"),
                        "jobs_found": llm_extracted_count,
                        "jobs_normalized": len(passing),
                        "non_job_filtered": len(nonjob),
                        "gate_eligible_count": len(passing),
                        "normalized_count": len(passing),
                        "jobs_new": 0,
                        "jobs_duplicate": 0,
                        "duplicate_count": 0,
                        "inserted_count": 0,
                        "failure_category": cat,
                        "error": err,
                        "duration_ms": duration,
                        "fallback_used": fallback_used,
                        "primary_failure": primary_failure,
                        # New observability fields (additive, no recall change)
                        "provider_raw_count": int(provider_raw_count or 0),
                        "llm_extracted_count": llm_extracted_count,
                        "site_mismatch_count": site_mismatch_count,
                        "site_mismatch_examples": site_mismatch_examples,
                        "source_native_count": int(source_native_count or 0),
                        "alternate_domain_count": int(alternate_domain_count or 0),
                        "external_result_count": int(external_result_count or 0),
                        "provider_attempts": _prov_hist,
                    }
                    # Record health + observed mode
                    try:
                        # Update observed success tracking
                        if cat == "SUCCESS" and jobs:
                            try:
                                src.observed_mode = actual_mode
                                src.observed_success_count = int(getattr(src, "observed_success_count", 0) or 0) + 1
                            except Exception:
                                pass
                        svc.record_run(src.id, res)
                        svc.finish_source_run(rid, res)
                    except Exception:
                        pass
                    outcome = (f"{len(jobs)} job{'' if len(jobs) == 1 else 's'}" if jobs else
                               "couldn't be read this time" if status == "failed" else
                               "skipped, because of your job preferences" if cat == "FILTERED" else "no matching jobs")
                    self._emit("source_done", f"{src.name or src.host}: {outcome}",
                               agent="web_research", status="done" if status == "success" else "error",
                               source_id=src.id, host=src.host, adapter=actual_adapter, mode=actual_mode, fallback_used=fallback_used,
                               jobs_found=len(jobs), provider_raw_count=provider_raw_count, llm_extracted_count=llm_extracted_count, site_mismatch_count=site_mismatch_count, failure_category=cat, duration_ms=duration)
                    logger.info(f"[orchestrator] source {src.host} role={getattr(src,'source_role','?')} primary={getattr(src,'primary_mode','?')} actual={actual_mode} fallback={fallback_used} found={len(jobs)} provider_raw={provider_raw_count} llm_extracted={llm_extracted_count} site_mismatch={site_mismatch_count} normalized={len(passing)} non_job_filtered={len(nonjob)} cat={cat} ms={duration} err={err!r}")
                    per_source.append(res)
                    # Tag jobs with truthful source attribution (host not primary, mode truthful)
                    # Only gate survivors are tagged/extended: NON_JOB creates no
                    # canonical identity, attribution, Match, Priority, or OI.
                    # Attribution classification: SOURCE_NATIVE vs ALTERNATE vs EXTERNAL (SEARCH only, no drop)
                    _ALLOWED_ALT = {
                        "builtin.com": {"builtinla.com", "builtinaustin.com", "builtinboston.com", "builtinnyc.com", "builtinsf.com", "builtinseattle.com", "builtinchicago.com", "builtincolorado.com"},
                    }
                    for j in passing:
                        j["_source_id"] = src.id
                        j["_source_name"] = src.name
                        j["_source_host"] = src.host
                        j["_source_mode"] = actual_mode
                        j["_source_adapter"] = actual_adapter
                        j["_source_url"] = j.get("url")
                        j["_fallback_used"] = fallback_used
                        j["_primary_failure"] = primary_failure
                        # Attribution: discovery_source vs job_host
                        try:
                            from urllib.parse import urlparse as _up2
                            _jh2 = (_up2(j.get("url") or "").netloc or "").lower().split(":")[0]
                            if _jh2.startswith("www."):
                                _jh2 = _jh2[4:]
                            _sh2 = (src.host or "").lower()
                            if _sh2.startswith("www."):
                                _sh2 = _sh2[4:]
                            j["_job_host"] = _jh2
                            j["_discovery_source"] = _sh2
                            if actual_mode == "SEARCH":
                                if _jh2 == _sh2 or (_jh2 and _sh2 and _jh2.endswith("." + _sh2)):
                                    j["_attribution_class"] = "SOURCE_NATIVE"
                                elif _jh2 in _ALLOWED_ALT.get(_sh2, set()):
                                    j["_attribution_class"] = "ALTERNATE_SOURCE_DOMAIN"
                                else:
                                    # No verified alternate mapping → EXTERNAL
                                    j["_attribution_class"] = "EXTERNAL_RESULT" if _jh2 else "UNKNOWN"
                            else:
                                j["_attribution_class"] = "SOURCE_NATIVE"
                        except Exception:
                            j["_attribution_class"] = "UNKNOWN"
                            j["_job_host"] = ""
                            j["_discovery_source"] = (src.host or "").lower()
                    # Only extend successes; failures contribute 0 jobs but are tracked
                    if passing:
                        all_listings.extend(passing)
                    # Fallback detection: if any search source used broadened query, mark
                    # but do NOT hide per-source failure — per-source contract is authoritative
                except Exception as e:
                    duration = int((time.time() - t0) * 1000)
                    from core.ai.errors import sanitize_exception_message
                    # Strip stack trace: only first line, no newlines, sanitized
                    raw = str(e).split("\n")[0].split("Traceback")[0].strip()
                    safe = sanitize_exception_message(raw)[:500]
                    # Use policy adapter for exception case as well
                    try:
                        _pm = getattr(src, "primary_mode", "AUTO")
                        from core.services.job_source_adapters import _mode_to_adapter
                        _actual_adapter = _mode_to_adapter(_pm) if _pm and _pm!="AUTO" else getattr(src, "adapter", "SearchAdapter")
                        _actual_mode = _pm if _pm and _pm!="AUTO" else "SEARCH"
                    except Exception:
                        _actual_adapter = getattr(src, "adapter", "SearchAdapter")
                        _actual_mode = "UNKNOWN"
                    res = {"source_id": src.id, "run_row_id": rid, "status": "failed", "adapter": _actual_adapter, "mode": _actual_mode,
                           "jobs_found": 0, "jobs_normalized": 0, "non_job_filtered": 0, "jobs_new": 0, "jobs_duplicate": 0,
                           "failure_category": "UNKNOWN", "error": safe, "duration_ms": duration, "fallback_used": False,
                           "provider_raw_count": 0, "llm_extracted_count": 0, "site_mismatch_count": 0, "site_mismatch_examples": [],
                           "source_native_count": 0, "alternate_domain_count": 0, "external_result_count": 0, "provider_attempts": []}
                    try:
                        svc.record_run(src.id, res)
                        svc.finish_source_run(rid, res)
                    except Exception:
                        pass
                    per_source.append(res)
                    self.results["errors"].append(f"{src.host}: {safe}")
                    self._emit("source_done", f"{src.name or src.host}: couldn't be read this time", agent="web_research", status="error")
                    logger.error(f"[orchestrator] source {src.host} failed: {safe}")

            def _safe_one(src):
                try:
                    _one_source(src)
                except Exception as e:  # a logging failure must not stop the other boards
                    logger.error(f"[orchestrator] source {getattr(src, 'host', '?')} could not be logged: {e}")

            boards = [s for s in sources if s.id in prefetched]
            others = [s for s in sources if s.id not in prefetched]
            for n, src in enumerate(others):
                self._emit("source_start", f"Reading {src.name or src.host} ({n + 1} of {len(others)})",
                           agent="web_research", pct=20 + 30 * n // len(others))
                _safe_one(src)
                _give_memory_back()
            # Each board's log is a few database round trips; 700+ boards one by one took over an
            # hour (and in parallel the round trips only got slower), so board logs are queued and
            # written together, and the per-board progress lines become one summary line.
            if boards:
                n_before = len(all_listings)
                self._emit("source_start", f"Checking the jobs from {len(boards)} company job boards", agent="web_research", pct=50)
                self._quiet_sources = True
                try:
                    with getattr(svc, "deferred_logs", __import__("contextlib").nullcontext)():
                        for src in boards:
                            _safe_one(src)
                finally:
                    self._quiet_sources = False
                with_jobs = sum(1 for r in per_source if r.get("source_id") in {b.id for b in boards} and r.get("jobs_found"))
                self._emit("source_done", f"Company boards: {len(boards)} read, {with_jobs} with jobs that fit, "
                                          f"{len(all_listings) - n_before} jobs", agent="web_research", status="done")

            # Attach per-source telemetry to results for UI (Pipeline Status) — truthful, no hidden fallback
            self.results["sources"] = per_source
            self.results["sources_configured"] = len(sources)
            self.results["sources_attempted"] = len(per_source)
            self.results["sources_succeeded"] = sum(1 for r in per_source if r["status"] == "success" and r["failure_category"] == "SUCCESS")
            self.results["sources_failed"] = sum(1 for r in per_source if r["status"] == "failed" or r["failure_category"] not in ("SUCCESS", "NO_RESULTS", "FILTERED"))
            # Explicit fallback: true if any source used fallback (primary HTML failed → SEARCH succeeded)
            self.results["fallback_used"] = any(r.get("fallback_used") for r in per_source)
            # Also expose per-source fallback details for UI diagnostics
            self.results["fallback_details"] = [r for r in per_source if r.get("fallback_used")]
            self.results["non_job_filtered"] = sum(int(r.get("non_job_filtered", 0) or 0) for r in per_source)
            self.results["provider_raw_count"] = sum(int(r.get("provider_raw_count", 0) or 0) for r in per_source)
            self.results["llm_extracted_count"] = sum(int(r.get("llm_extracted_count", 0) or r.get("jobs_found", 0) or 0) for r in per_source)
            self.results["site_mismatch_count"] = sum(int(r.get("site_mismatch_count", 0) or 0) for r in per_source)
            self.results["source_native_count"] = sum(int(r.get("source_native_count", 0) or 0) for r in per_source)
            self.results["alternate_domain_count"] = sum(int(r.get("alternate_domain_count", 0) or 0) for r in per_source)
            self.results["external_result_count"] = sum(int(r.get("external_result_count", 0) or 0) for r in per_source)
            # Aggregate mismatch examples (cap 5)
            _examples: list[dict] = []
            for r in per_source:
                for ex in (r.get("site_mismatch_examples") or [])[:1]:
                    if len(_examples) < 5:
                        _examples.append({"source_id": r.get("source_id"), "host": r.get("host", ""), **ex})
            self.results["site_mismatch_examples"] = _examples
            # Provider histogram: per-provider attempts aggregated across sources
            _hist: dict[str, dict] = {}
            for r in per_source:
                for pa in (r.get("provider_attempts") or []):
                    prov = str(pa.get("provider") or "")[:20].lower()
                    if not prov:
                        continue
                    if prov not in _hist:
                        _hist[prov] = {"provider": prov, "attempts": 0, "successes": 0, "rate_limited": 0, "auth": 0, "payment_required": 0, "provider_error": 0, "timeouts": 0, "unknown": 0}
                    _hist[prov]["attempts"] += int(pa.get("attempts") or 0)
                    cat = str(pa.get("final_category") or "").upper()
                    if cat == "SUCCESS":
                        _hist[prov]["successes"] += 1
                    elif cat == "RATE_LIMITED":
                        _hist[prov]["rate_limited"] += 1
                    elif cat in ("AUTH", "AUTH_REQUIRED"):
                        _hist[prov]["auth"] += 1
                    elif cat == "PAYMENT_REQUIRED":
                        _hist[prov]["payment_required"] += 1
                    elif cat == "PROVIDER_ERROR":
                        _hist[prov]["provider_error"] += 1
                    elif cat == "TIMEOUT":
                        _hist[prov]["timeouts"] += 1
                    else:
                        _hist[prov]["unknown"] += 1
            self.results["provider_histogram"] = _hist
            logger.info(f"[orchestrator] Multi-source found {len(all_listings)} jobs across {len(sources)} sources "
                        f"({self.results['sources_succeeded']} succeeded, {self.results['sources_failed']} failed) fallback_used={self.results['fallback_used']} "
                        f"non_job_filtered={self.results['non_job_filtered']} provider_raw={self.results['provider_raw_count']} llm_extracted={self.results['llm_extracted_count']} site_mismatch={self.results['site_mismatch_count']} native={self.results['source_native_count']} alternate={self.results['alternate_domain_count']} external={self.results['external_result_count']}")
            return all_listings
        except Exception as e:
            from core.ai.errors import sanitize_exception_message, classify_error
            safe = sanitize_exception_message(str(e))
            logger.error(f"[orchestrator] Web research failed: {safe}")
            meta = classify_error(e)
            self.results["failure_category"] = meta["category"]
            self.results["retryable"] = meta["retryable"]
            self.results["errors"].append(f"Web research: {safe}")
            return []

    def _sanitize_company(self, company) -> str:
        if not company or str(company).strip().lower() in ("none", "null", "n/a", "", "unknown"):
            return "Company Not Extracted"
        return str(company).strip()

    # Step 2: process one job
    def _save_rule_rejections(self, jobs):
        """Check every job against the fit rules; save the ones they turn down in one
        batch (still with their reasons) and return the rest, in the same order."""
        try:
            from core.services.fit_rules import check as _fit_check, fit_context
            _prof, _res, _m = fit_context()
        except Exception as e:
            logger.warning(f"[orchestrator] fit rules unavailable, every job goes to scoring: {_sanitize_error(str(e))}")
            return list(jobs)
        keep, turned_down = [], []
        for job in jobs:
            try:
                flags = _fit_check(job, _prof, _res, _m)
            except Exception:
                flags = []
            (turned_down if flags else keep).append((job, flags))
        if not turned_down:
            return [j for j, _ in keep]
        try:
            from db.db_client import get_db
            saved = get_db().insert_jobs_batch(turned_down, status="skipped")
            self._record_batch_attributions([j for j, _ in turned_down])
        except Exception as e:  # fall back to saving one by one
            logger.warning(f"[orchestrator] batch save failed, saving one by one: {_sanitize_error(str(e))}")
            saved = 0
            for job, flags in turned_down:
                self._save_to_db(job, {"should_apply": False, "reason": "; ".join(flags)}, status="skipped")
                saved += 1
        self.results["skipped"] += len(turned_down)
        from collections import Counter
        top = Counter(f.split(" (")[0] for _, fl in turned_down for f in fl).most_common(3)
        why = ", ".join(f"{r} ({n})" for r, n in top)
        logger.info(f"[orchestrator] Rules turned down {len(turned_down)} of {len(jobs)} new jobs ({why}); {saved} saved")
        self._emit("skip_job", f"Turned down {len(turned_down)} of {len(jobs)} new jobs by your rules: {why}",
                   agent="fit_scorer", status="done")
        return [j for j, _ in keep]

    def _save_unscored(self, jobs):
        """Save jobs that passed the rules in one batch, status 'found' and no score yet,
        so they are on the Jobs page before AI scoring starts."""
        if not jobs:
            return 0
        try:
            from db.db_client import get_db
            saved = get_db().insert_jobs_batch([(j, []) for j in jobs], status="found")
            self._record_batch_attributions(jobs)
        except Exception as e:  # scoring still saves each job as before
            logger.warning(f"[orchestrator] saving unscored jobs failed: {_sanitize_error(str(e))}")
            return 0
        self.results["jobs_saved_unscored"] = saved
        logger.info(f"[orchestrator] Saved {saved} new jobs before scoring")
        self._emit("jobs_saved", f"Saved {saved} new jobs; they're on the Jobs page now, scores follow",
                   agent="orchestrator", status="done")
        return saved

    def _own_email(self, job) -> dict | None:
        """A first email made only of facts in this person's resume. None without one: then the old template is used."""
        from core.services.contacts import drafts
        facts = drafts.resume_facts(self.user_id) if self.user_id is not None else {}
        if not facts.get("name"):
            return None
        subject, body = drafts.template(facts, "", job.get("title") or "", self._sanitize_company(job.get("company")))
        return {"to": job.get("hr_email") or "", "subject": subject, "body": body, "missing_placeholders": []}

    def _with_backlog(self, candidates):
        """This run's jobs plus saved jobs earlier runs didn't get to score."""
        try:
            from db.db_client import get_db
            limit = int(os.getenv("MAX_JOBS_SCORED_PER_RUN", "150")) * 4
            backlog = get_db().unscored_jobs(limit=limit, exclude_urls=[j.get("url") for j in candidates if j.get("url")])
        except Exception as e:
            logger.warning(f"[orchestrator] unscored backlog unavailable: {_sanitize_error(str(e))}")
            return list(candidates)
        if backlog:
            logger.info(f"[orchestrator] {len(backlog)} saved jobs from earlier runs still need a score")
        self.results["jobs_backlog"] = len(backlog)
        return list(candidates) + backlog

    def _record_batch_attributions(self, jobs):
        from core.services.job_attribution_service import get_attribution_service
        from core.services.job_canonical_service import compute_canonical_id
        items = []
        for j in jobs:
            if not j.get("_source_id"):
                continue
            try:
                cid = compute_canonical_id(j.get("title"), j.get("company"), j.get("location"), j.get("url"))
            except Exception:
                cid = None
            items.append(dict(source_id=j.get("_source_id"), source_name=j.get("_source_name") or j.get("_source_host") or "Unknown",
                              host=j.get("_source_host") or "unknown", mode=j.get("_source_mode") or "SEARCH",
                              adapter=j.get("_source_adapter") or "SearchAdapter", source_url=j.get("url") or "",
                              job_url=j.get("url"), canonical_id=cid, title=j.get("title"), company=j.get("company"),
                              location=j.get("location")))
        if items:
            get_attribution_service().record_observations(items)

    def _step_process_job(self, job, draft=True):
        """Score one job and, when it fits and `draft` is on, prepare the application. True if prepared."""
        title   = job.get("title",   "Unknown Role")
        company = self._sanitize_company(job.get("company"))
        logger.info(f"\n[orchestrator] -> Processing: {title} at {company}")
        self._emit("process_job", f"Evaluating {title} at {company}", agent="fit_scorer")

        try:
            # PRD R7: rule-based fresher / India / role checks first, so an obvious
            # miss never costs an AI call. The job is still saved, with its reasons.
            try:
                from core.services.fit_rules import check as _fit_check, fit_context
                _prof, _res, _m = fit_context()
                _flags = _fit_check(job, _prof, _res, _m)
            except Exception:
                _flags = []
            if _flags:
                reason = "; ".join(_flags)
                logger.info(f"[orchestrator]   x Skip (rules) -- {reason}")
                self._emit("skip_job", f"Skipped {company}: {reason}", agent="fit_scorer", status="done")
                self.results["skipped"] += 1
                self._save_to_db(job, {"should_apply": False, "reason": reason}, status="skipped")
                return False
            # Agent 18: tailor resume + cover letter
            resume_dict = self.parsed_resume.model_dump() if hasattr(self.parsed_resume, 'model_dump') else self.parsed_resume
            app_result = self.job_agent.process(job, self.profile, resume_dict)
            self._count_basic_score(app_result)

            if not app_result.get("should_apply"):
                reason = app_result.get("reason", "below fit threshold")
                logger.info(f"[orchestrator]   x Skip -- {reason}")
                self._emit("skip_job", f"Skipped {company}: {reason}", agent="fit_scorer", status="done")
                self.results["skipped"] += 1
                self._save_to_db(job, app_result, status="skipped")
                return False

            self.results["good_matches"] += 1
            if not draft:
                # Its documents are made when the person opens the job and chooses Prepare.
                app_result = {**app_result, "tailored_resume_path": None, "cover_letter_path": None}
                self._save_to_db(job, app_result, status="found")
                self._emit("job_done", f"{title} at {company} fits you", agent="fit_scorer", status="done")
                return False

            self._emit("tailoring", f"Tailoring resume for {company}", agent="job_application")

            # At this point we are drafting an application (resume + cover letter)
            self.results["applications_drafted"] += 1
            self.results["emails_drafted"] += 1
            # Keep jobs_applied in sync for backward compatibility
            self.results["jobs_applied"] = self.results["applications_drafted"]

            fit_score = app_result.get("fit_score", 0)
            logger.info(f"[orchestrator]   Fit score: {fit_score}/100 -- proceeding")

            # Ensure we have a recruiter email (hr_email) for the job
            if not job.get("hr_email"):
                self._emit("discover_recruiter", f"Finding recruiter for {company}", agent="web_research")
                discovered = self.recruiter_agent.find_email(job)
                if discovered:
                    job["hr_email"] = discovered

            # Agent 05: draft email (template-based primary, LLM fallback)
            self._emit("draft_email", f"Drafting email for {company}", agent="email_drafting")

            try:
                email = self._own_email(job) or build_cold_email(job, self.profile, app_result)
                if not email.get("body") or email.get("missing_placeholders"):
                    logger.warning(
                        f"[orchestrator] Template email incomplete "
                        f"(missing: {email.get('missing_placeholders')}) — falling back to LLM"
                    )
                    email = self.email_agent.draft_email(job, self.profile)
            except FileNotFoundError as e:
                logger.warning(f"[orchestrator] {_sanitize_error(str(e))} — using LLM email drafting instead")
                email = self.email_agent.draft_email(job, self.profile)

            # Validate email
            warnings = self.email_agent.validate_email(email, self.profile)
            for w in warnings:
                logger.warning(f"[orchestrator]   Email warning: {w}")

            # Send or queue
            sent = False
            if self.auto_apply and not self.dry_run and job.get("hr_email"):
                sent = self._send_email(email, app_result)
                if sent:
                    self.results["applications_submitted"] += 1
                    self.results["emails_sent"] += 1
            else:
                mode = "DRY RUN" if self.dry_run else "AUTO_APPLY=false"
                logger.info(f"[orchestrator]   [{mode}] Email drafted but not sent")

            # Save to DB
            status = "sent" if sent else ("draft" if self.dry_run else "ready")
            self._save_to_db(job, app_result, email, status=status)

            self.results["applications"].append({
                "title":     title,
                "company":   company,
                "fit_score": fit_score,
                "status":    status,
                "email_to":  email.get("to"),
                "subject":   email.get("subject"),
            })

            self._emit("job_done", f"Processed {company}", agent="orchestrator", status="done")
            return True

        except Exception as e:
            logger.error(f"[orchestrator]   Error processing {company}: {_sanitize_error(str(e))}", exc_info=True)
            self._emit("job_error", f"Error on {company}: {e}", agent="orchestrator", status="error", error=str(e))
            self.results["errors"].append(f"{company} ({title}): {e}")
            return False

    def _count_basic_score(self, app_result):
        m = app_result.get("materials") or {}
        # The same rules also replace a low AI score; AI did answer then.
        if m.get("fallback_used") and "llm_score_overridden" not in m:
            self.results["basic_scored"] += 1

    # Email sending
    def _send_email(self, email, app_result):
        try:
            from email_module.sender import GmailSender
            sender = GmailSender()
            attachments = []
            for key in ("tailored_resume_path", "cover_letter_path"):
                path = app_result.get(key)
                if path and os.path.exists(path):
                    attachments.append(path)
            return sender.send(
                to=email["to"], subject=email["subject"],
                body=email["body"], attachments=attachments, user_id=self.user_id,
            )
        except Exception as e:
            logger.warning(f"[orchestrator] Email send failed: {_sanitize_error(str(e))}")
            return False

    # Persistence Model: Model B — incremental per-job transactions
    # Each job is persisted via _save_to_db() in its own transaction (db.insert_job).
    # If process dies after N jobs, first N are committed, rest not. Replay is safe
    # via canonical_id/URL idempotency (db.url_exists + ON CONFLICT) and
    # last_seen_at update, not duplicate insertion. Counters (jobs_inserted etc.)
    # are recomputed from authoritative DB state on replay, not double-incremented.

    # DB helpers — all use get_db() (PostgreSQL via DBClient)
    def _deduplicate(self, jobs):
        from db.db_client import get_db
        db = get_db()
        new = []
        # Batch in-memory grouping for same job from different hosts in same run (host not primary)
        _batch_seen: set[str] = set()
        try:
            from core.services.canonical_identity_service import get_canonical_identity_service, _extract_stable_id, _normalize_type
            from core.services.job_canonical_service import _normalize_company, normalize_title, _normalize_location
        except Exception:
            _batch_seen = set()  # fallback
            _extract_stable_id = lambda u,s: None  # type: ignore
            _normalize_company = lambda x: (x or "").lower().strip()  # type: ignore
            normalize_title = lambda x: x or ""  # type: ignore
            _normalize_location = lambda x: (x or "").lower().strip()  # type: ignore
            _normalize_type = lambda x: (x or "").lower().strip()  # type: ignore
            get_canonical_identity_service = lambda: None  # type: ignore
        # For cross-source resolver, reuse one connection for candidate lookup to avoid O(N^2)
        # Preserve existing url_exists semantics, additive tiered identity for host - not primary
        try:
            from core.services.canonical_identity_service import get_canonical_identity_service
            resolver = get_canonical_identity_service()
        except Exception:
            resolver = None
        conn = None
        try:
            conn = db._conn()
        except Exception:
            conn = None
        # Batched read prefetch (Phase 31): collapse N url_exists + N
        # find_candidates round-trips into ~2 queries with IDENTICAL results
        # (same predicates, same evaluation order, no writes in between).
        # Any prefetch failure falls back to the per-job path below.
        _prefetched_urls = None
        _prefetched_cands = None
        if jobs:
            try:
                _prefetched_urls = db.urls_exist([
                    j.get("url") or f"{j.get('company','')}-{j.get('title','')}" for j in jobs
                ])
            except Exception:
                _prefetched_urls = None
            if resolver and conn:
                try:
                    _prefetched_cands = resolver.find_candidates_batch(
                        [j.get("company") or "" for j in jobs], conn)
                except Exception:
                    _prefetched_cands = None
        for job in jobs:
            url = job.get("url") or f"{job.get('company','')}-{job.get('title','')}"
            # In-batch duplicate check (same underlying job observed via different hosts in same pipeline run)
            try:
                company_n = _normalize_company(job.get("company"))
                title_n = " ".join(normalize_title(job.get("title") or "").lower().split())
                loc_n = _normalize_location(job.get("location"))
                type_n = _normalize_type(job.get("type"))
                stable = _extract_stable_id(job.get("url"), job.get("source")) or ""
                batch_key = f"{company_n}|{title_n}|{loc_n}|{type_n}|{stable}"
                if batch_key and batch_key in _batch_seen and company_n and title_n:
                    # Same job as earlier in this batch (host not primary) -> duplicate, will be attributed via batch extra
                    continue
            except Exception:
                pass
            if _prefetched_urls is not None:
                _exists = url in _prefetched_urls
            else:
                _exists = db.url_exists(url)
            if _exists:
                try:
                    _batch_seen.add(batch_key)  # type: ignore
                except Exception:
                    pass
                continue
            # Cross-host tiered identity vs DB: if same underlying job exists via different host, treat as duplicate
            if resolver and conn:
                try:
                    if _prefetched_cands is not None:
                        candidates = list(_prefetched_cands.get(
                            (job.get("company") or "").strip().lower(), []))
                    else:
                        candidates = resolver.find_candidates(job, conn)
                    hit = resolver.resolve(job, candidates)
                    if hit is not None:
                        try:
                            _batch_seen.add(batch_key)  # type: ignore
                        except Exception:
                            pass
                        continue
                except Exception:
                    pass
            try:
                _batch_seen.add(batch_key)  # type: ignore
            except Exception:
                pass
            new.append(job)
        if conn:
            try:
                db._put_conn(conn)
            except Exception:
                pass
        return new

    def _daily_count(self):
        try:
            from db.db_client import get_db
            return get_db().daily_sent_count()
        except Exception:
            return 0

    def _save_to_db(self, job, app_result, email=None, status="found"):
        from db.db_client import get_db
        db = get_db()
        now = datetime.now().isoformat()
        draft = None
        if self.user_id is not None and email:
            # The job row is shared: keep the score there and the draft with its owner.
            draft = dict(status=status, email_subject=email.get("subject"), email_body=email.get("body"),
                         tailored_resume_path=app_result.get("tailored_resume_path"),
                         cover_letter_path=app_result.get("cover_letter_path"))
            app_result = {**app_result, "tailored_resume_path": None, "cover_letter_path": None}
            email, status = {"to": email.get("to")}, "found"
        try:
            # Jobs saved unscored at the start of scoring get their result filled in;
            # anything not saved yet (a pasted or uploaded job) is inserted as before.
            try:
                updated = db.update_job_result(job.get("url"), app_result, email, status=status)
            except Exception as e:
                logger.warning(f"[orchestrator] score update failed, inserting: {_sanitize_error(str(e))}")
                updated = False
            if updated:
                if draft:
                    self._save_own_draft(db, job, draft)
                else:
                    self._save_email_record(db, job, app_result, email, now)
                return
            db.insert_job(job, app_result, email, status=status)
            # 33.1 Record cross-source attribution for canonical (additive, no duplicate canonical)
            try:
                if job.get("_source_id"):
                    from core.services.job_attribution_service import get_attribution_service
                    from core.services.job_canonical_service import compute_canonical_id
                    cid = None
                    try:
                        cid = compute_canonical_id(job.get("title"), job.get("company"), job.get("location"), job.get("url"))
                    except Exception:
                        pass
                    get_attribution_service().record_observation(
                        source_id=job.get("_source_id"), source_name=job.get("_source_name") or job.get("_source_host") or "Unknown",
                        host=job.get("_source_host") or "unknown", mode=job.get("_source_mode") or "SEARCH",
                        adapter=job.get("_source_adapter") or "SearchAdapter", source_url=job.get("url") or "",
                        job_url=job.get("url"), canonical_id=cid, title=job.get("title"), company=job.get("company"), location=job.get("location"),
                    )
            except Exception as e:
                logger.warning(f"[orchestrator] attribution (new) failed: {_sanitize_error(str(e))}")

            # Also save email record
            if draft:
                self._save_own_draft(db, job, draft)
            else:
                self._save_email_record(db, job, app_result, email, now)
        except Exception as e:
            logger.error(f"[orchestrator] DB save failed: {_sanitize_error(str(e))}")

    def _save_own_draft(self, db, job, draft):
        conn = db._conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM jobs WHERE url = %s", (job.get("url"),))
                row = cur.fetchone()
        finally:
            db._put_conn(conn)
        if not row or not db.save_job_draft(row[0], self.user_id, **draft):
            logger.error("[orchestrator] The job was saved but its draft was not")

    def _save_email_record(self, db, job, app_result, email, now):
        if not email:
            return
        conn = db._conn()
        try:
            with conn.cursor() as cur:
                url = job.get("url") or f"{job.get('company','')}-{job.get('title','')}"
                cur.execute("SELECT id FROM jobs WHERE url = %s", (url,))
                row = cur.fetchone()
                job_id = row[0] if row else 0
                cur.execute("""
                    INSERT INTO emails (job_id, hr_email, subject, body_text, status,
                                       resume_path, cover_letter_path, created_at)
                    VALUES (%s,%s,%s,%s,%s,%s,%s,%s)
                """, (
                    job_id, email.get("to"), email.get("subject"),
                    email.get("body"), "drafted",
                    app_result.get("tailored_resume_path"),
                    app_result.get("cover_letter_path"), now
                ))
            conn.commit()
        except Exception as inner_e:
            conn.rollback()
            logger.error(f"[orchestrator] Email record save failed: {inner_e}")
        finally:
            db._put_conn(conn)

    # Helpers
    def _theirs(self, job: dict) -> dict:
        """A job someone pasted or uploaded is saved for them alone (migration 039)."""
        from core.services import my_jobs
        job.setdefault("url", f"manual-{datetime.now().strftime('%Y%m%d%H%M%S%f')}")
        if self.user_id is not None and my_jobs.can_keep_private():
            job["private_to"] = self.user_id
        return job

    def _text_to_job_dict(self, text):
        cleaned = " ".join(text.split())
        email_match = re.search(r"[\w.+-]+@[\w-]+\.[\w.-]+", cleaned)
        hr_email = email_match.group(0).rstrip(".,;:") if email_match else None

        title = "Manual Job"
        company = "Unknown Company"
        at_match = re.search(
            r"(?P<title>[A-Z][A-Za-z0-9 +/#.&-]{2,80})\s+at\s+(?P<company>[A-Z][A-Za-z0-9 .&-]{2,80})",
            cleaned,
        )
        if at_match:
            title = at_match.group("title").strip(" .,-")
            company = at_match.group("company").split(".")[0].strip(" .,-")

        location = "N/A"
        if re.search(r"\bremote\b", cleaned, re.IGNORECASE):
            location = "Remote"

        role_type = "fulltime"
        if re.search(r"\bintern(ship)?\b", cleaned, re.IGNORECASE):
            role_type = "internship"
        elif re.search(r"\bcontract\b", cleaned, re.IGNORECASE):
            role_type = "contract"

        profile_skills = []
        for key in ("languages", "frameworks", "tools"):
            profile_skills.extend(self.profile.get("skills", {}).get(key, []))
        required_skills = []
        lower_text = cleaned.lower()
        for skill in profile_skills:
            pattern = r"(?<![a-z0-9])" + re.escape(skill.lower()) + r"(?![a-z0-9])"
            if re.search(pattern, lower_text):
                required_skills.append(skill)

        return {
            "title": title, "company": company,
            "location": location, "type": role_type,
            "hr_email": hr_email,
            "url": f"manual-{datetime.now().strftime('%Y%m%d%H%M%S%f')}",
            "source": "manual_text",
            "description_snippet": text[:1200],
            "jd_text": text,
            "required_skills": required_skills,
        }

    def _finalise(self):
        self.results["finished_at"] = datetime.now().isoformat()
        self._save_run_log()
        logger.info(f"\n[orchestrator] Pipeline DONE")
        logger.info(f"  Jobs found:   {self.results['jobs_found']}")
        logger.info(f"  Filtered:     {self.results['jobs_filtered']}")
        logger.info(f"  Applied:      {self.results['jobs_applied']}")
        logger.info(f"  Emails sent:  {self.results['emails_sent']}")
        logger.info(f"  Status:       {self.results['status']}")
        return self.results

    def _save_run_log(self):
        try:
            from db.db_client import get_db
            db = get_db()
            run_id = self.results["run_id"]
            db.start_run_log(run_id, self.results.get("triggered_by", ""))
            db.update_run_log(run_id,
                jobs_found=self.results.get("jobs_found", 0),
                jobs_filtered=self.results.get("jobs_filtered", 0),
                jobs_applied=self.results.get("jobs_applied", 0),
                emails_sent=self.results.get("emails_sent", 0),
                errors_count=len(self.results.get("errors", [])),
                status=self.results["status"],
                summary=self.results,
            )
        except Exception as e:
            logger.warning(f"[orchestrator] Run log save failed: {_sanitize_error(str(e))}")

    def save_run_summary(self):
        path = os.path.join(
            self.log_dir,
            f"run_{datetime.now().strftime('%Y-%m-%d_%H-%M-%S')}.json"
        )
        with open(path, "w") as f:
            json.dump(self.results, f, indent=2)
        logger.info(f"[orchestrator] Run summary saved: {path}")
        return path
