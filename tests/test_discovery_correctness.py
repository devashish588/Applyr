"""
Discovery correctness regression:
- source-registry isolation (hermetic: production get_db() strictly blocked)
- completion-banner semantics (static assertions; no frontend harness exists,
  following the test_hardening_release.py file-content convention)
"""
from pathlib import Path
from unittest.mock import patch

from core.services.job_source_service import JobSourceService

_BUILTIN_HOSTS = [
    "linkedin.com", "wellfound.com", "indeed.com", "ycombinator.com",
    "weworkremotely.com", "remoteok.com", "builtin.com", "dice.com",
    "glassdoor.com", "naukri.com", "remotive.com", "arc.dev",
]


def _blocked_db():
    return patch("db.db_client.get_db", side_effect=RuntimeError("test isolation: production blocked"))


class TestRegistryIsolation:
    def test_registry_ops_need_no_production_db(self):
        # Every DB access funnels through JobSourceService._db(); with it
        # blocked the full upsert/delete round-trip must still succeed
        # purely in-memory, proving production DATABASE_URL is unreachable.
        with _blocked_db():
            svc = JobSourceService()
            assert svc._db() is None
            js = svc.upsert("https://custom.example.com/careers2", name="Custom")
            assert svc.get(js.id) is not None
            assert svc.delete(js.id) is True
            assert svc.get(js.id) is None

    def test_custom_url_cannot_reach_production(self):
        # Replays the contamination scenario (upsert same URL, disable,
        # upsert again, delete) with production strictly blocked: all state
        # stays instance-local and a fresh instance never observes it.
        with _blocked_db():
            svc = JobSourceService()
            js = svc.upsert("https://custom.example.com/careers2", name="Custom")
            svc.set_enabled(js.id, False)
            assert svc.get(js.id).enabled is False
            js2 = svc.upsert("https://custom.example.com/careers2", name="Custom")
            assert svc.delete(js2.id) is True
            assert svc.get(js.id) is None
            assert all("custom.example.com" not in s.host for s in JobSourceService().list_sources())

    def test_example_fixture_cannot_persist(self):
        with _blocked_db():
            svc = JobSourceService()
            js = svc.upsert("https://example.com/careers-test-dry")
            assert svc.get(js.id) is not None
            assert svc.delete(js.id) is True
            assert svc.get(js.id) is None
            assert all(s.host != "example.com" for s in JobSourceService().list_sources())

    def test_builtin_sources_remain_available(self):
        with _blocked_db():
            enabled = JobSourceService().list_enabled()
            hosts = {s.host for s in enabled}
            assert len(enabled) >= 12
            for h in _BUILTIN_HOSTS:
                assert any(h in host for host in hosts), f"missing {h}"


class TestCompletionBanner:
    @staticmethod
    def _content() -> str:
        return Path("frontend/src/pages/pipeline-run.tsx").read_text(encoding="utf-8", errors="ignore")

    def test_old_library_count_banner_gone(self):
        # The old banner bound run completion to the GET /api/jobs population
        # (capped at 100), so a 0-job run displayed "100 jobs".
        assert "Pipeline completed — {jobs?.length" not in self._content()

    def test_run_result_wording(self):
        # Phase 26 contract (locked): run-result wording is scope-explicit.
        # Current-run discovered/extracted, current-run new, already-known,
        # and library total must be visually distinct strings — never a bare
        # "N jobs found" that conflates run scope with library scope.
        c = self._content()
        # current-run discovered/extracted wording
        assert "jobs extracted" in c
        # current-run new wording
        assert "new ·" in c
        # already-known wording
        assert "already known" in c
        # library total is clearly separate from run counts
        assert "Job Library" in c
        # tailoring/draft counts are marked as this-run
        assert "Tailored:" in c
        assert "Drafts prepared" in c
        assert "this run" in c
        # existing application backlog is clearly separate
        assert "existing backlog" in c
        # old scope-conflating literals must be gone
        assert "jobs found" not in c
        assert "new jobs" not in c

    def test_library_kpi_present(self):
        assert "Library:" in self._content()

    def test_uses_done_event_results(self):
        c = self._content()
        assert "jobs_found" in c
        assert "jobs_inserted" in c
