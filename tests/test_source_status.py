"""What the latest discovery run did not read, and why, in plain words."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

from core.services import source_status as st

NOW = datetime(2026, 12, 30, 12, 0, tzinfo=timezone.utc)


def _src(sid, name=None, enabled=True, host="jobs.lever.co", **kw):
    return SimpleNamespace(**{"id": sid, "name": name or sid.title(), "enabled": enabled, "host": host,
                              "primary_mode": "ATS", "last_run_at": "2026-12-30T11:00:00+00:00",
                              "last_success_at": "2026-12-24T09:00:00+00:00", **kw})


def _res(sid, cat="SUCCESS", **kw):
    return {"source_id": sid, "failure_category": cat, "mode": "ATS", "error": None,
            "jobs_found": 0, "provider_attempts": [], **kw}


def _run(results, hours_ago=1, **summary):
    end = NOW - timedelta(hours=hours_ago)
    return {"run_id": "r1", "started_at": (end - timedelta(minutes=6)).isoformat(), "finished_at": end.isoformat(),
            "status": "completed", "summary": {"sources": results, **summary}}


def _status(results=(), sources=(), newer=(), **kw):
    return st.build_status(_run(list(results), **kw), list(newer), list(sources), NOW)


def _codes(status):
    return [w["code"] for w in status["warnings"]]


# ── Every source lands in exactly one group ─────────────────────────────────
def test_each_source_is_in_one_group():
    s = _status(
        [_res("a"), _res("b", "NO_RESULTS"), _res("c", "FILTERED", error="fulltime_only"), _res("d", "TIMEOUT")],
        [_src("a"), _src("b"), _src("c"), _src("d"), _src("off", enabled=False, last_run_at=None),
         _src("off2", enabled=False), _src("new")])
    assert s["counts"] == {"tried": 4, "read": 2, "skipped": 1, "failed": 1, "off": 2, "not_in_run": 1}
    assert [r["name"] for r in s["read"]] == ["A", "B"]
    assert [r["name"] for r in s["failed"]] == ["D"]
    assert {r["name"]: r["never_run"] for r in s["off"]} == {"Off": True, "Off2": False}
    assert [r["name"] for r in s["not_in_run"]] == ["New"]


def test_a_source_switched_off_after_the_run_keeps_its_result():
    s = _status([_res("a", "TIMEOUT")], [_src("a", enabled=False)])
    assert (s["counts"]["failed"], s["counts"]["off"]) == (1, 0)


def test_a_source_removed_since_the_run_is_still_counted():
    s = _status([_res("gone", "TIMEOUT")], [])
    assert s["counts"]["tried"] == 1
    assert s["failed"][0]["name"] == "A removed source"
    assert s["failed"][0]["last_worked"] is None


def test_skipped_sources_with_the_same_reason_are_combined():
    lists = [_res(f"l{i}", "FILTERED", error="Skipped: profile is set to full-time roles only (fulltime_only)")
             for i in range(3)]
    s = _status(lists, [_src(f"l{i}") for i in range(3)])
    assert [(g["reason"], g["count"]) for g in s["skipped"]] == [("Internship lists, and you chose full-time only", 3)]


def test_failed_sources_say_when_they_last_worked():
    s = _status([_res("a", "TIMEOUT")], [_src("a")])
    assert datetime.fromisoformat(s["failed"][0]["last_worked"]) == datetime(2026, 12, 24, 9, tzinfo=timezone.utc)


# ── Plain reasons ───────────────────────────────────────────────────────────
@pytest.mark.parametrize("cat,words", [
    ("TIMEOUT", "Timed out"),
    ("RATE_LIMITED", "Too many requests"),
    ("HTTP_ERROR", "Page not found or site error"),
    ("BLOCKED", "Blocked by the site"),
    ("ROBOTS_DISALLOWED", "The site's rules don't allow it"),
    ("AUTH", "Needs a sign-in or access key"),
    ("AUTH_REQUIRED", "Needs a sign-in or access key"),
    ("PAYMENT_REQUIRED", "A paid service has no credit left"),
    ("PARSER_ERROR", "The page could not be understood"),
    ("SCHEMA_CHANGED", "The page could not be understood"),
    ("UNSUPPORTED", "Applyr can't read this kind of page"),
    ("UNSUPPORTED_SOURCE", "Applyr can't read this kind of page"),
    ("NETWORK", "Could not connect"),
    ("NETWORK_ERROR", "Could not connect"),
    ("PROVIDER_ERROR", "AI services failed"),
    ("UNKNOWN", "Failed for an unknown reason"),
    ("SOMETHING_NEW", "Failed for an unknown reason"),
    (None, "Failed for an unknown reason"),
])
def test_every_failure_has_plain_words(cat, words):
    assert st.reason_for(_res("a", cat, error="Traceback: secret /srv/x.py")) == (words, None)


def test_a_known_404_says_page_not_found():
    assert st.reason_for(_res("a", "HTTP_ERROR", error="Ashby API 404 HTTP_ERROR"))[0] == "Page not found"


def test_the_first_failure_is_shown_when_the_backup_failed_too():
    r = _res("a", "PROVIDER_ERROR", mode="SEARCH", fallback_used=True, primary_failure="TIMEOUT",
             error="All AI providers unavailable")
    assert st.reason_for(r) == ("Timed out", "Web search was tried next and failed too: AI services failed")


def test_a_search_that_only_failed_on_ai_says_so():
    r = _res("a", "PAYMENT_REQUIRED", mode="SEARCH",
             provider_attempts=[{"provider": "x", "attempts": 1, "final_category": "PAYMENT_REQUIRED"}])
    assert st.reason_for(r) == ("AI services failed", None)


def test_no_raw_error_is_returned():
    s = _status([_res("a", "UNKNOWN", error="Traceback secret-detail")], [_src("a")])
    assert "secret-detail" not in json.dumps(s)


# ── Names ───────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("name,host,shown", [
    ("Weworkremotely.Com", "weworkremotely.com", "We Work Remotely"),
    ("builtin.com", "builtin.com", "Built In"),
    ("Indeed (JobSpy)", "in.indeed.com", "Indeed"),
    ("Naukri (JobSpy)", "www.naukri.com", "Naukri"),
    ("Databricks", "boards.greenhouse.io", "Databricks"),
    ("My own list", "example.org", "My own list"),
    (None, "example.org", "example.org"),
    (None, None, "Unknown site"),
])
def test_site_names(name, host, shown):
    assert st.site_name(name, host) == shown


# ── Warnings ────────────────────────────────────────────────────────────────
@pytest.mark.parametrize("hours,text", [
    (23.9, None),
    (24.1, "No discovery run has finished for 24 hours"),
    (47, "No discovery run has finished for 47 hours"),
    (97, "No discovery run has finished for 4 days"),
])
def test_warns_when_discovery_has_not_run_for_a_day(hours, text):
    s = _status([_res("a")], [_src("a")], hours_ago=hours)
    assert [w["text"] for w in s["warnings"] if w["code"] == "stale"] == ([text] if text else [])


AI_FAILED = [{"provider": "groq", "attempts": 1, "final_category": "PROVIDER_ERROR"}]
AI_OK = [{"provider": "groq", "attempts": 1, "final_category": "SUCCESS"}]


@pytest.mark.parametrize("attempts,extra,text", [
    ([AI_OK], {"basic_scored": 0}, None),
    ([AI_FAILED, AI_OK], {}, None),
    ([[]], {}, None),
    ([AI_OK], {"basic_scored": 1},
     "AI was unavailable for 1 job, so it got a basic score and cover letter"),
    ([AI_FAILED], {"basic_scored": 10},
     "AI was unavailable for 10 jobs, so they got basic scores and cover letters"),
    ([AI_FAILED], {"basic_scored": 0}, "AI failed while searching for jobs in this run"),
    ([AI_FAILED], {},
     "AI failed while searching for jobs in this run, so scores and cover letters may be the basic kind"),
])
def test_warns_when_ai_was_down(attempts, extra, text):
    s = _status([_res(f"s{i}", provider_attempts=a) for i, a in enumerate(attempts)], [], **extra)
    assert [w["text"] for w in s["warnings"] if w["code"] == "ai_down"] == ([text] if text else [])


def _newer(status, minutes_ago=30, triggered_by="cron"):
    return {"run_id": "r2", "status": status, "triggered_by": triggered_by,
            "started_at": (NOW - timedelta(minutes=minutes_ago)).isoformat(), "finished_at": None}


@pytest.mark.parametrize("newer,codes", [
    ([], []),
    ([_newer("RUNNING", 10)], ["running"]),
    ([_newer("running", 300)], ["unfinished"]),
    ([_newer("TIMED_OUT")], ["unfinished"]),
    ([_newer("failed"), _newer("failed")], ["unfinished"]),
    ([_newer("completed_empty")], []),
])
def test_says_when_a_newer_run_did_not_finish(newer, codes):
    assert _codes(_status([_res("a")], [_src("a")], newer=newer)) == codes


def test_no_run_yet():
    s = st.build_status(None, [], [_src("a"), _src("b", enabled=False)], NOW)
    assert s["run"] is None and s["warnings"] == []
    assert s["counts"] == {"tried": 0, "read": 0, "skipped": 0, "failed": 0, "off": 1, "not_in_run": 1}


def test_times_without_a_zone_are_the_servers_local_time():
    local = datetime(2026, 12, 30, 16, 38)
    assert st.aware("2026-12-30T16:38:00") == local.astimezone()
    assert st.aware("2026-12-30T16:38:00").tzinfo is not None
    assert st.aware("rubbish") is None and st.aware(None) is None


# ── Which run is used, through the real endpoint and database ───────────────
@pytest.fixture
def web(monkeypatch):
    from tests.conftest import require_isolated_test_db
    from core.services.job_source_service import reset_job_source_service
    db = require_isolated_test_db()
    import ui.app as webapp
    monkeypatch.setattr(webapp.limiter, "enabled", False)
    reset_job_source_service()

    def sql(q, args=()):
        conn = db._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(q, args)
            conn.commit()
        finally:
            db._put_conn(conn)

    ids = []

    def add(run_id, minutes_ago, summary, status="completed", triggered_by="cron"):
        # in the future, so rows other tests left behind are always older
        t = (datetime.now(timezone.utc) + timedelta(days=3650) - timedelta(minutes=minutes_ago)).isoformat()
        sql("INSERT INTO run_log (run_id, triggered_by, started_at, finished_at, status, summary_json) "
            "VALUES (%s,%s,%s,%s,%s,%s)", (run_id, triggered_by, t, t, status, summary))
        ids.append(run_id)

    client = webapp.app.test_client()
    client.add = add
    yield client
    sql("DELETE FROM run_log WHERE run_id = ANY(%s)", (ids,))
    reset_job_source_service()


GOOD = json.dumps({"sources": [_res("x-gone", "TIMEOUT")]})


def test_the_newest_run_with_source_results_is_used(web):
    web.add("st-old", 60, GOOD)
    web.add("st-new", 50, GOOD)
    web.add("st-empty", 40, None)
    web.add("st-broken", 30, "{not json")
    web.add("st-paste", 20, json.dumps({"sources": []}), triggered_by="paste")
    body = web.get("/api/sources/latest-run").get_json()
    assert body["success"] is True
    assert body["run"]["run_id"] == "st-new"
    assert body["counts"]["failed"] == 1


def test_a_failed_pasted_post_is_not_a_failed_discovery(web):
    web.add("st-new", 50, GOOD)
    web.add("st-paste", 20, None, status="failed", triggered_by="paste")
    assert web.get("/api/sources/latest-run").get_json()["warnings"] == []


# ── The run counts jobs that were scored without AI ─────────────────────────
@pytest.mark.parametrize("materials,count", [
    ({"fallback_used": True}, 1),
    ({"fallback_used": True, "llm_score_overridden": 20}, 0),  # AI answered; its low score was replaced
    ({}, 0),
])
def test_run_counts_jobs_scored_without_ai(materials, count):
    from pipeline.orchestrator import Orchestrator
    o = Orchestrator.__new__(Orchestrator)
    o.results = {"basic_scored": 0}
    o._count_basic_score({"materials": materials})
    assert o.results["basic_scored"] == count
