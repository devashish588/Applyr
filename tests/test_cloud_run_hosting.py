"""Hosting behind Firebase Hosting + Cloud Run.

Firebase Hosting cuts requests at 60s and forwards only the "__session" cookie;
Cloud Run (request-billed) gives the container CPU only while a request is open.
So the progress stream ends every SSE_CYCLE_SECONDS and the browser reconnects,
without losing the run's live queue, and OAuth redirects use PUBLIC_URL.
"""
import json
import queue
import time

import pytest


@pytest.fixture
def appmod(monkeypatch):
    import ui.app as appmod
    monkeypatch.setattr(appmod, "SSE_CYCLE_SECONDS", 0.3)
    yield appmod
    for rid in ("cycle-run", "idle-run"):
        appmod._pipeline_queues.pop(rid, None)


def _events(resp):
    body = resp.get_data(as_text=True)
    return [json.loads(l[len("data: "):]) for l in body.splitlines() if l.startswith("data: ")], body


def test_stream_ends_each_cycle_and_reconnect_resumes_the_same_run(appmod):
    q = queue.Queue()
    q.last_put = time.monotonic()
    appmod._pipeline_queues["cycle-run"] = q
    client = appmod.app.test_client()

    q.put({"step": "search", "msg": "Searching", "pct": 10})
    t0 = time.monotonic()
    first, body = _events(client.get("/api/pipeline/stream/cycle-run"))
    assert time.monotonic() - t0 < 5  # ended by the cycle, well inside Firebase's 60s
    assert [e["step"] for e in first] == ["search"]
    assert body.startswith("retry: 2000")
    assert "cycle-run" in appmod._pipeline_queues  # kept for the reconnect

    q.put({"step": "done", "msg": "Finished", "pct": 100})
    second, _ = _events(client.get("/api/pipeline/stream/cycle-run"))
    assert [e["step"] for e in second] == ["done"]
    assert "cycle-run" not in appmod._pipeline_queues  # last event sent: dropped


def test_idle_run_still_reports_no_activity(appmod):
    q = queue.Queue()
    q.last_put = time.monotonic() - appmod.SSE_IDLE_TIMEOUT_SECONDS - 1
    appmod._pipeline_queues["idle-run"] = q
    events, _ = _events(appmod.app.test_client().get("/api/pipeline/stream/idle-run"))
    assert events[-1]["step"] == "timeout"
    assert "idle-run" not in appmod._pipeline_queues


def test_api_replies_are_not_cacheable_by_a_cdn(appmod):
    resp = appmod.app.test_client().get("/api/healthz")
    assert resp.headers["Cache-Control"] == "private, no-store"


def test_oauth_redirects_use_the_public_address(appmod, monkeypatch):
    from core.services import auth_service
    monkeypatch.delenv("GOOGLE_OAUTH_REDIRECT_URI", raising=False)
    monkeypatch.setenv("PUBLIC_URL", "https://applyr-demo.web.app/")
    with appmod.app.test_request_context("/", base_url="https://applyr-backend-xyz.a.run.app"):
        assert auth_service._redirect_uri() == "https://applyr-demo.web.app/api/auth/callback"
        assert appmod.public_base_url() == "https://applyr-demo.web.app"
    monkeypatch.delenv("PUBLIC_URL")
    with appmod.app.test_request_context("/", base_url="http://localhost:5000"):
        assert appmod.public_base_url() == "http://localhost:5000"
