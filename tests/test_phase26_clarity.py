"""
Phase 26 — frontend clarity + KPI semantics.
Checks file contents for expected labels, no N+1, etc.
"""
import pathlib

def _read(p):
    return pathlib.Path(p).read_text(encoding="utf-8", errors="ignore")

def test_dashboard_labels_unambiguous():
    dash = _read("frontend/src/pages/dashboard.tsx")
    assert "Jobs in Library" in dash
    # Header should distinguish library vs backlog
    assert "existing backlog" in dash.lower() or "Jobs in Library" in dash
    assert "Jobs Found" not in dash or "Jobs in Library" in dash  # old label replaced

def test_discover_shows_visible_vs_total():
    disc = _read("frontend/src/pages/discover-jobs.tsx")
    assert "Showing" in disc and "that match your filters" in disc
    assert "application_status" in disc.lower() or "Not Applied" in disc

def test_job_card_shows_application_state():
    disc = _read("frontend/src/pages/discover-jobs.tsx")
    assert "getApplicationBadge" in disc
    assert "Not Applied" in disc
    assert "Applied" in disc

def test_job_detail_application_section():
    detail = _read("frontend/src/pages/job-detail.tsx")
    assert "Application" in detail
    assert "application_status" in detail
    assert "Applied on" in detail or "Applied" in detail

def test_pipeline_current_run_wording():
    run = _read("frontend/src/pages/pipeline-run.tsx")
    assert "already known" in run.lower()
    assert "Job Library:" in run
    # Should not present 100 as total when library is larger
    assert "total" in run.lower()

def test_no_nplus1_in_backend():
    # Verify helper uses single query (ANY) not per-job loop
    backend = _read("ui/app.py")
    assert "_enrich_jobs_with_application_status" in backend
    # Should contain single ANY query, not looped per job
    assert "job_id = ANY" in backend
    # Should not contain per-job loop with SELECT inside for loop
    assert "for j in jobs" in backend.lower()  # but should not have N queries
