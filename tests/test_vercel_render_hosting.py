"""The free Vercel + Render setup: Vercel serves the frontend and forwards
/api to the Render backend, so the browser sees one origin."""
import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
VERCEL = json.loads((ROOT / "frontend" / "vercel.json").read_text())
RENDER = (ROOT / "render.yaml").read_text()


def _env(key):
    """The line after `- key: KEY` in render.yaml (no YAML parser in requirements)."""
    m = re.search(rf"- key: {key}\n\s+(\w+): (\S+)", RENDER)
    assert m, f"{key} missing from render.yaml"
    return m.group(1), m.group(2).strip('"')


def test_api_is_forwarded_to_render_before_the_spa_fallback():
    rewrites = VERCEL["rewrites"]
    assert rewrites[0] == {
        "source": "/api/:path*",
        "destination": "https://applyr-backend.onrender.com/api/:path*",
    }
    assert rewrites[-1] == {"source": "/(.*)", "destination": "/index.html"}


def test_vercel_never_caches_api_responses():
    api_headers = [h for h in VERCEL["headers"] if h["source"] == "/api/:path*"]
    assert api_headers == [
        {"source": "/api/:path*", "headers": [{"key": "x-vercel-enable-rewrite-caching", "value": "0"}]}
    ]


def test_render_runs_only_the_backend():
    assert re.findall(r"^  - type: (\w+)", RENDER, re.M) == ["web"]
    assert re.findall(r"^    name: (\S+)", RENDER, re.M) == ["applyr-backend"]
    assert re.search(r"^    plan: free$", RENDER, re.M)


def test_backend_uses_first_party_cookies_and_the_vercel_address():
    assert _env("SESSION_COOKIE_SAMESITE") == ("value", "Lax")
    assert _env("SESSION_COOKIE_SECURE") == ("value", "true")
    # Both are the Vercel address, entered in the dashboard.
    assert _env("PUBLIC_URL") == ("sync", "false")
    assert _env("FRONTEND_URL") == ("sync", "false")
