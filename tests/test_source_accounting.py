"""
Phase 22 Part B — source-level new/duplicate reconciliation.

Pure unit tests on reconcile_source_new_duplicates with fabricated dicts.
No DB, no network. Proves the counters increment on insert/duplicate,
survive finalization via finish_source_run refresh, and reconcile with
run-level inserted counts.
"""
import pytest

from pipeline.orchestrator import reconcile_source_new_duplicates


def _job(sid, url):
    return {"title": "T", "company": "C", "url": url, "source": sid,
            "_source_id": sid, "location": "Remote"}


def _res(sid, normalized, rid=None):
    return {"source_id": sid, "status": "success", "adapter": "XAdapter",
            "mode": "JSON", "jobs_found": normalized, "jobs_normalized": normalized,
            "jobs_new": 0, "jobs_duplicate": 0, "failure_category": "SUCCESS",
            "run_row_id": rid}


class _FakeSvc:
    def __init__(self):
        self.calls = []

    def finish_source_run(self, rid, res):
        self.calls.append((rid, dict(res)))


# 3. new counter increments when source jobs are inserted
def test_new_increments_on_insert():
    per = [_res("s1", 2, rid=11)]
    all_l = [_job("s1", "https://x/1"), _job("s1", "https://x/2")]
    new_l = list(all_l)
    svc = _FakeSvc()
    out = reconcile_source_new_duplicates(per, all_l, new_l, svc)
    assert out[0]["jobs_new"] == 2
    assert out[0]["jobs_duplicate"] == 0
    # 5. counters survive finalization (refresh carries reconciled numbers)
    assert svc.calls and svc.calls[0][0] == 11
    assert svc.calls[0][1]["jobs_new"] == 2
    assert svc.calls[0][1]["jobs_duplicate"] == 0


# 4. duplicate counter increments when source jobs do not survive
def test_duplicate_increments_on_miss():
    per = [_res("s1", 3, rid=12)]
    all_l = [_job("s1", "https://x/1"), _job("s1", "https://x/2"), _job("s1", "https://x/3")]
    new_l = [_job("s1", "https://x/1")]
    reconcile_source_new_duplicates(per, all_l, new_l, _FakeSvc())
    assert per[0]["jobs_new"] == 1
    assert per[0]["jobs_duplicate"] == 2


# 7. per-source new+dup == normalized; run total reconciles with inserted
def test_totals_reconcile_with_inserted():
    per = [_res("s1", 2, rid=21), _res("s2", 2, rid=22)]
    all_l = [_job("s1", "https://x/1"), _job("s1", "https://x/2"),
             _job("s2", "https://x/3"), _job("s2", "https://x/4")]
    new_l = [_job("s1", "https://x/1"), _job("s2", "https://x/3"), _job("s2", "https://x/4")]
    reconcile_source_new_duplicates(per, all_l, new_l, _FakeSvc())
    assert per[0]["jobs_new"] + per[0]["jobs_duplicate"] == per[0]["jobs_normalized"] == 2
    assert per[1]["jobs_new"] + per[1]["jobs_duplicate"] == per[1]["jobs_normalized"] == 2
    # 6. run-level inserted equals actual inserted jobs
    assert sum(r["jobs_new"] for r in per) == len(new_l) == 3


def test_cross_source_first_wins():
    per = [_res("s1", 2, rid=31), _res("s2", 2, rid=32)]
    all_l = [_job("s1", "https://x/U"), _job("s1", "https://x/V"),
             _job("s2", "https://x/U"), _job("s2", "https://x/W")]
    new_l = [_job("s1", "https://x/U"), _job("s1", "https://x/V")]
    reconcile_source_new_duplicates(per, all_l, new_l, _FakeSvc())
    assert (per[0]["jobs_new"], per[0]["jobs_duplicate"]) == (2, 0)
    assert (per[1]["jobs_new"], per[1]["jobs_duplicate"]) == (0, 2)
    assert sum(r["jobs_new"] for r in per) == len(new_l)


def test_empty_survivors_all_duplicate():
    per = [_res("s1", 2, rid=41)]
    all_l = [_job("s1", "https://x/1"), _job("s1", "https://x/2")]
    reconcile_source_new_duplicates(per, all_l, [], _FakeSvc())
    assert per[0]["jobs_new"] == 0
    assert per[0]["jobs_duplicate"] == 2


def test_no_row_id_skips_refresh_but_counts():
    per = [_res("s1", 1, rid=None)]
    all_l = [_job("s1", "https://x/1")]
    svc = _FakeSvc()
    reconcile_source_new_duplicates(per, all_l, list(all_l), svc)
    assert per[0]["jobs_new"] == 1
    assert svc.calls == []


def test_no_svc_still_mutates():
    per = [_res("s1", 1, rid=51)]
    all_l = [_job("s1", "https://x/1")]
    out = reconcile_source_new_duplicates(per, all_l, list(all_l), None)
    assert out[0]["jobs_new"] == 1
    assert out[0]["jobs_duplicate"] == 0


def test_run_full_pipeline_wires_reconciliation(tmp_path, monkeypatch):
    # End-to-end through the real run_full_pipeline seam (all IO mocked):
    # per-source results gain jobs_new/jobs_duplicate and the persisted
    # source-run rows are refreshed with them. Would have caught a NameError
    # from mis-scoped variables at the call site.
    import os
    from unittest.mock import MagicMock, patch
    from pipeline.orchestrator import Orchestrator

    monkeypatch.setenv("LOG_DIR", str(tmp_path))
    jobs = [
        {"title": "T1", "company": "C1", "url": "https://x/1", "source": "a.com",
         "_source_id": "s1", "location": "Remote", "type": "fulltime",
         "hr_email": None, "description_snippet": "d1", "jd_text": "d1",
         "required_skills": []},
        {"title": "T2", "company": "C2", "url": "https://x/2", "source": "b.com",
         "_source_id": "s2", "location": "Remote", "type": "fulltime",
         "hr_email": None, "description_snippet": "d2", "jd_text": "d2",
         "required_skills": []},
    ]
    orch = Orchestrator(run_id="recwire1")
    orch.resume_blocked = False
    orch.parsed_resume = MagicMock()
    orch.parsed_resume.model_dump.return_value = {}
    orch.job_agent = MagicMock()
    orch.job_agent.process.return_value = {"should_apply": False, "reason": "t", "fit_score": 10}
    orch.results["sources"] = [
        dict(_res("s1", 1, rid=71), status="success", failure_category="SUCCESS"),
        dict(_res("s2", 1, rid=72), status="success", failure_category="SUCCESS"),
    ]
    refreshed = []

    class _Svc:
        def finish_source_run(self, rid, res):
            refreshed.append((rid, dict(res)))

    with patch.object(Orchestrator, "_step_discover", return_value=list(jobs)):
        with patch("db.db_client.get_db") as mdb:
            mdb.return_value.url_exists.return_value = False
            mdb.return_value.daily_sent_count.return_value = 0
            with patch("core.services.job_source_service.get_job_source_service") as mgs:
                mgs.return_value = _Svc()
                with patch.object(Orchestrator, "save_run_summary", return_value="x"):
                    out = orch.run_full_pipeline(triggered_by="test")
    assert out["jobs_inserted"] == 2
    by_id = {r["source_id"]: r for r in out["sources"]}
    assert by_id["s1"]["jobs_new"] == 1 and by_id["s1"]["jobs_duplicate"] == 0
    assert by_id["s2"]["jobs_new"] == 1 and by_id["s2"]["jobs_duplicate"] == 0
    assert sum(r["jobs_new"] for r in out["sources"]) == out["jobs_inserted"]
    got = {rid: res for rid, res in refreshed}
    assert set(got) == {71, 72}
    assert got[71]["jobs_new"] == 1 and got[72]["jobs_new"] == 1
