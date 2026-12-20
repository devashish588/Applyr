"""
Phase 39 — Pilot Decision decommission regression.

Proves the Pilot Decision feature is fully removed from runtime while
historical state is preserved:
- backend decision routes/helpers absent (ui/app.py)
- frontend decisions module/page/route/nav/controls absent
- historical migration artifact retained (db/migrations/014*.sql untouched)
- Discover Jobs + Job Detail intact (Phase 26 markers present)
- normal application creation/lifecycle code intact

Hermetic: no DB, no network. Flask test client only hits routing (404 paths
never reach handlers).
"""
from pathlib import Path

REPO = Path(__file__).parent.parent


def _app():
    from ui.app import app
    app.config["TESTING"] = True
    return app.test_client()


# 1. backend decision routes absent
def test_decision_routes_absent():
    c = _app()
    assert c.post("/api/jobs/1/decision", json={"action": "SHORTLIST"}).status_code == 404
    assert c.get("/api/jobs/1/decision").status_code == 404
    assert c.get("/api/decisions/stats").status_code == 404
    assert c.get("/api/decisions/export").status_code == 404


# 1b. backend decision helpers absent from module namespace
def test_decision_helpers_absent():
    import ui.app as appmod
    for name in ("api_job_decision", "api_job_decision_get", "api_decisions_stats",
                 "api_decisions_export", "_get_recommendation_snapshot"):
        assert not hasattr(appmod, name), name
    src = (REPO / "ui" / "app.py").read_text(encoding="utf-8", errors="ignore")
    assert "human_decisions" not in src
    assert "Human Decision Pilot" not in src


# 2/3. frontend pilot surface absent
def test_frontend_pilot_surface_absent():
    assert not (REPO / "frontend" / "src" / "api" / "decisions.ts").exists()
    assert not (REPO / "frontend" / "src" / "pages" / "pilot-analytics.tsx").exists()
    app_tsx = (REPO / "frontend" / "src" / "App.tsx").read_text(encoding="utf-8", errors="ignore")
    assert "/pilot" not in app_tsx
    assert "pilot-analytics" not in app_tsx
    sidebar = (REPO / "frontend" / "src" / "components" / "layout" / "app-sidebar.tsx").read_text(encoding="utf-8", errors="ignore")
    assert "/pilot" not in sidebar
    assert "Pilot Decisions" not in sidebar


# 4/5. DecisionControls absent from Discover + Detail
def test_decision_controls_absent():
    for page in ("discover-jobs.tsx", "job-detail.tsx"):
        src = (REPO / "frontend" / "src" / "pages" / page).read_text(encoding="utf-8", errors="ignore")
        assert "DecisionControls" not in src, page
        assert "fetchDecision" not in src, page
        assert "postDecision" not in src, page
        assert "api/decisions" not in src, page


# 6/7. pages still functional (Phase 26 + core markers intact)
def test_pages_intact_after_removal():
    discover = (REPO / "frontend" / "src" / "pages" / "discover-jobs.tsx").read_text(encoding="utf-8", errors="ignore")
    assert "getApplicationBadge" in discover
    # Phase 47: Discover heading renamed ("Opportunity Feed" -> "Discover Jobs")
    # so it no longer collides with the Feed page; page intact either way.
    assert "Discover Jobs" in discover
    assert "Opportunity Feed" not in discover
    assert "JobCard" in discover
    detail = (REPO / "frontend" / "src" / "pages" / "job-detail.tsx").read_text(encoding="utf-8", errors="ignore")
    assert "Application Status" in detail
    assert "OpportunityIntelligenceSection" in detail
    assert "View Active Application" in detail


# 8. normal application flow intact (routes + service, untouched)
def test_application_flow_intact():
    from core.services.application_service import get_application_service
    svc = get_application_service()
    assert hasattr(svc, "create_application")
    assert hasattr(svc, "apply_application")
    src = (REPO / "ui" / "app.py").read_text(encoding="utf-8", errors="ignore")
    assert "/api/applications" in src
    assert "create_application" in src


# 9. historical migration artifact retained (NOT deleted)
def test_migration_014_retained():
    migs = list((REPO / "db" / "migrations").glob("014*.sql"))
    assert len(migs) == 1, "014 migration file must remain as historical record"
    content = migs[0].read_text(encoding="utf-8", errors="ignore")
    assert "human_decisions" in content
    assert "DROP TABLE" not in content.upper()
