"""Queued run logs: a discovery run reads 700+ company boards, so their run logs and
source results are queued and written in a few statements instead of one by one."""
import uuid

from tests.conftest import require_isolated_test_db
from tests.test_job_hide import _exec, _one


def test_queued_logs_are_written_once_and_final_counts_reach_them():
    client = require_isolated_test_db()
    from core.services.job_source_service import JobSourceService
    svc = JobSourceService()
    svc._db = lambda: client
    m = f"defer-{uuid.uuid4().hex[:8]}"
    run_id = f"run-{m}"
    ids = [f"{m}-a", f"{m}-b"]
    try:
        for sid in ids:
            _exec(client, "INSERT INTO job_sources (id, name, url, host, enabled, source_type, adapter, created_at, updated_at)"
                          " VALUES (%s,%s,%s,%s,TRUE,'ats','ATSAdapter','2026-01-01','2026-01-01')",
                  (sid, sid, f"https://{sid}.example", f"{sid}.example"))
        rids = {}
        with svc.deferred_logs():
            for sid in ids:
                rids[sid] = svc.start_source_run(run_id, sid, "ATSAdapter")
            # nothing is written while queuing
            assert _one(client, "SELECT COUNT(*) FROM job_source_runs WHERE run_id=%s", (run_id,))[0] == 0
            svc.finish_source_run(rids[ids[0]], {"status": "success", "jobs_found": 3, "failure_category": "SUCCESS"})
            svc.finish_source_run(rids[ids[1]], {"status": "failed", "error": "boom", "failure_category": "NETWORK"})
            svc.record_run(ids[0], {"status": "success", "jobs_found": 3, "failure_category": "SUCCESS", "duration_ms": 10})
            svc.record_run(ids[1], {"status": "failed", "error": "boom", "failure_category": "NETWORK"})
        rows = _one(client, "SELECT COUNT(*), SUM(jobs_found), COUNT(*) FILTER (WHERE finished_at IS NOT NULL) "
                            "FROM job_source_runs WHERE run_id=%s", (run_id,))
        assert tuple(rows) == (2, 3, 2)
        a = _one(client, "SELECT last_job_count, last_success_at IS NOT NULL, last_failure_at IS NULL, enabled "
                         "FROM job_sources WHERE id=%s", (ids[0],))
        assert tuple(a) == (3, True, True, True)
        b = _one(client, "SELECT last_error, failure_category, last_success_at IS NULL FROM job_sources WHERE id=%s", (ids[1],))
        assert tuple(b) == ("boom", "NETWORK", True)

        # the run's final counts arrive later with the placeholder ids, also batched
        with svc.deferred_logs():
            svc.finish_source_run(rids[ids[0]], {"status": "success", "jobs_found": 3, "jobs_new": 2,
                                                 "jobs_duplicate": 1, "failure_category": "SUCCESS"})
        got = _one(client, "SELECT jobs_new, jobs_duplicate, jobs_found FROM job_source_runs "
                           "WHERE run_id=%s AND source_id=%s", (run_id, ids[0]))
        assert tuple(got) == (2, 1, 3)
    finally:
        _exec(client, "DELETE FROM job_source_runs WHERE run_id=%s", (run_id,))
        _exec(client, "DELETE FROM job_sources WHERE id = ANY(%s)", (ids,))
