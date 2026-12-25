"""Applyr MCP server: tools list with safety annotations, calls go to the right API
routes with the right bodies, results are trimmed, and errors read clearly."""
import json

import anyio
import httpx
import pytest

pytest.importorskip("mcp")
from mcp import Client  # noqa: E402

from mcp_server import applyr_mcp  # noqa: E402


def _fake_api(monkeypatch, routes):
    """routes: {(method, path): (status, body)}; records each request."""
    seen = []

    def handler(req: httpx.Request):
        seen.append((req.method, req.url.path, dict(req.url.params), req.content.decode() or None))
        status, body = routes.get((req.method, req.url.path), (404, {"error": "no route"}))
        return httpx.Response(status, json=body)

    monkeypatch.setattr(applyr_mcp, "_client",
                        lambda: httpx.AsyncClient(base_url="http://applyr.test", transport=httpx.MockTransport(handler)))
    return seen


def _call(tool, args=None):
    async def go():
        async with Client(applyr_mcp.mcp) as c:
            return await c.call_tool(tool, args or {})
    return anyio.run(go)


def _tools():
    async def go():
        async with Client(applyr_mcp.mcp) as c:
            return (await c.list_tools()).tools
    return {t.name: t for t in anyio.run(go)}


def _data(result):
    if result.structured_content is not None:
        sc = result.structured_content
        return sc.get("result", sc) if isinstance(sc, dict) and list(sc) == ["result"] else sc
    return json.loads(result.content[0].text)


def test_tools_carry_safety_annotations():
    tools = _tools()
    assert len(tools) == 13
    for name in ("applyr_get_account", "applyr_get_today", "applyr_find_jobs", "applyr_get_job",
                 "applyr_get_applications", "applyr_get_run", "applyr_health"):
        assert tools[name].annotations.read_only_hint is True, name
    for name in ("applyr_skip_job", "applyr_save_job", "applyr_prepare_application",
                 "applyr_move_application", "applyr_interview_prep", "applyr_run_discovery"):
        a = tools[name].annotations
        assert a.read_only_hint is False and a.destructive_hint is False, name
    assert not [n for n in tools if "send" in n or "email" in n]   # nothing sends outside Applyr


def test_find_jobs_passes_filters_and_trims(monkeypatch):
    job = {"id": 7, "title": "AI Engineer", "company": "Acme", "url": "https://acme.io/7", "fit_score": None,
           "jd_text": "long text " * 500, "match_details_json": "{...}", "real_score": 80}
    seen = _fake_api(monkeypatch, {("GET", "/api/jobs"): (200, {"success": True, "jobs": [job], "filtered_total": 1,
                                                                "page": 1, "total_pages": 1, "has_next": False})})
    out = _data(_call("applyr_find_jobs", {"q": "ai", "experience": "fresher", "page_size": 99}))
    assert seen[0][2] == {"q": "ai", "experience": "fresher", "page": "1", "page_size": "25"}
    j = out["jobs"][0]
    assert j["id"] == 7 and j["fit_score"] is None and "jd_text" not in j and "match_details_json" not in j
    assert out["filtered_total"] == 1 and out["has_next"] is False


def test_save_and_move_application(monkeypatch):
    seen = _fake_api(monkeypatch, {
        ("POST", "/api/applications"): (409, {"error": "Application already exists for this job"}),
        ("POST", "/api/applications/3/move"): (200, {"success": True, "application": {"id": 3, "current_state": "CLOSED"}}),
    })
    assert _data(_call("applyr_save_job", {"job_id": 7})) == {"already_saved": True, "job_id": 7}
    assert json.loads(seen[0][3]) == {"job_id": 7}
    out = _data(_call("applyr_move_application", {"application_id": 3, "column": "closed", "outcome": "rejected"}))
    assert json.loads(seen[1][3]) == {"column": "closed", "outcome": "rejected"}
    assert out["application"]["current_state"] == "CLOSED"


def test_bad_column_is_refused_before_calling_applyr(monkeypatch):
    seen = _fake_api(monkeypatch, {})
    r = _call("applyr_move_application", {"application_id": 3, "column": "submitted"})
    assert r.is_error and not seen


def test_prepare_application_returns_the_drafts(monkeypatch):
    studio = {"studio_run_id": 11, "overall_status": "READY",
              "tailored_resume": {"status": "OK", "preview": "R" * 9000, "unsupported_claims_detected": []},
              "cover_letter": {"status": "OK", "text": "Dear team"},
              "outreach_preview": {"text": "Hi"}, "candidate": {"huge": "x" * 5000},
              "ats": {"details": {"requirement_coverage_percent": 72, "missing_supported": ["SQL"],
                                  "missing_unsupported": ["Go"]}}}
    _fake_api(monkeypatch, {("POST", "/api/applications/studio/7"): (200, {"success": True, "studio": studio})})
    out = _data(_call("applyr_prepare_application", {"job_id": 7}))
    assert out["cover_letter"]["text"] == "Dear team" and len(out["tailored_resume"]["preview"]) == 4000
    assert out["requirement_coverage_percent"] == 72 and out["missing_skills_you_lack"] == ["Go"]
    assert "candidate" not in out


def test_app_not_running_reads_clearly(monkeypatch):
    def down():
        def handler(req):
            raise httpx.ConnectError("refused", request=req)
        return httpx.AsyncClient(base_url="http://applyr.test", transport=httpx.MockTransport(handler))
    monkeypatch.setattr(applyr_mcp, "_client", down)
    r = _call("applyr_health")
    assert r.is_error and "not running" in r.content[0].text


def test_account_is_short_and_leaves_out_personal_details(monkeypatch):
    _fake_api(monkeypatch, {
        ("GET", "/api/resume-status"): (200, {"uploaded": True, "path": "D:\\resume\\master.pdf", "modified": "2026-12-22",
                                              "parsed": {"email": "me@x.io", "name": "Me", "confidence": 85, "skills_count": 29}}),
        ("GET", "/api/profile"): (200, {"profile": {"personal": {"phone": "123"}, "inferred_roles": ["Backend Engineer"]}}),
        ("GET", "/api/scheduler/runs"): (200, {"runs": [{"run_id": "r1", "status": "completed", "jobs_found": 4809,
                                                          "summary_json": "x" * 600000}]}),
    })
    out = _data(_call("applyr_get_account"))
    text = json.dumps(out)
    assert len(text) < 1000 and "me@x.io" not in text and "master.pdf" not in text and "123" not in text
    assert out["resume"]["confidence"] == 85 and out["preferences"]["target_roles"] == ["Backend Engineer"]
    assert out["last_run"]["jobs_found"] == 4809
