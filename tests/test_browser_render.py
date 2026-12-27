"""Browser rendering for careers pages whose jobs are drawn by JavaScript.

No real browser runs here: Scrapling's StealthyFetcher is replaced by a fake.
"""
from types import SimpleNamespace

import pytest
import scrapling.fetchers

from core.services import job_source_adapters as ad

SHELL = '<html><head><title>Careers</title></head><body><div id="root"></div><script src="/app.js"></script></body></html>'
RENDERED = """<html><body><h1>Open roles</h1>
<a href="/careers/101">Backend Engineer, Payments</a>
<a href="/careers/102">Data Analyst</a>
</body></html>"""
SRC = SimpleNamespace(url="https://acme.example/careers", name="Acme", host="acme.example")


class FakeFetcher:
    calls = []
    html = RENDERED
    status = 200

    @classmethod
    def fetch(cls, url, **kw):
        cls.calls.append((url, kw))
        return SimpleNamespace(status=cls.status, html_content=cls.html)


@pytest.fixture(autouse=True)
def _setup(monkeypatch):
    FakeFetcher.calls, FakeFetcher.html, FakeFetcher.status = [], RENDERED, 200
    monkeypatch.setattr(scrapling.fetchers, "StealthyFetcher", FakeFetcher, raising=False)
    monkeypatch.setattr(ad, "_browser_used", 0)
    monkeypatch.setattr(ad, "_robots_allowed", lambda url: True)
    monkeypatch.setattr(ad, "_http_get", lambda url: (200, SHELL, None))
    monkeypatch.delenv("APPLYR_BROWSER_FETCH", raising=False)
    monkeypatch.delenv("APPLYR_BROWSER_FETCH_MAX", raising=False)


def test_off_by_default_finds_nothing_and_opens_no_browser():
    jobs, cat, _, _ = ad.generic_html_adapter(SRC)
    assert jobs == [] and cat == "NO_RESULTS"
    assert FakeFetcher.calls == []


def test_js_shell_is_rendered_when_turned_on(monkeypatch):
    monkeypatch.setenv("APPLYR_BROWSER_FETCH", "1")
    jobs, cat, _, n = ad.generic_html_adapter(SRC)
    assert cat == "SUCCESS" and n == 2
    assert [j["url"] for j in jobs] == ["https://acme.example/careers/101", "https://acme.example/careers/102"]
    url, kw = FakeFetcher.calls[0]
    # Applyr's own user agent, no Cloudflare solving
    assert url == SRC.url and kw["useragent"] == ad.UA and kw["solve_cloudflare"] is False


def test_page_with_jobs_in_plain_html_never_opens_browser(monkeypatch):
    monkeypatch.setenv("APPLYR_BROWSER_FETCH", "1")
    monkeypatch.setattr(ad, "_http_get", lambda url: (200, RENDERED, None))
    jobs, cat, _, _ = ad.generic_html_adapter(SRC)
    assert cat == "SUCCESS" and len(jobs) == 2
    assert FakeFetcher.calls == []


def test_long_text_page_without_app_shell_is_not_rendered(monkeypatch):
    monkeypatch.setenv("APPLYR_BROWSER_FETCH", "1")
    prose = "<html><body><p>" + "We make tools for teams. " * 120 + "</p></body></html>"
    monkeypatch.setattr(ad, "_http_get", lambda url: (200, prose, None))
    ad.generic_html_adapter(SRC)
    assert FakeFetcher.calls == []


@pytest.mark.parametrize("host", ["www.linkedin.com", "in.indeed.com", "www.naukri.com", "www.glassdoor.co.in"])
def test_job_boards_are_never_rendered(monkeypatch, host):
    monkeypatch.setenv("APPLYR_BROWSER_FETCH", "1")
    assert ad._browser_render(f"https://{host}/jobs", host) is None
    assert FakeFetcher.calls == []


def test_robots_disallowed_is_never_rendered(monkeypatch):
    monkeypatch.setenv("APPLYR_BROWSER_FETCH", "1")
    monkeypatch.setattr(ad, "_robots_allowed", lambda url: False)
    assert ad._browser_render(SRC.url, SRC.host) is None
    assert FakeFetcher.calls == []


def test_challenge_page_counts_as_nothing(monkeypatch):
    monkeypatch.setenv("APPLYR_BROWSER_FETCH", "1")
    FakeFetcher.html = "<html><body><div class='cf-challenge'>Verify you are human</div></body></html>"
    assert ad._browser_render(SRC.url, SRC.host) is None


def test_non_200_render_counts_as_nothing(monkeypatch):
    monkeypatch.setenv("APPLYR_BROWSER_FETCH", "1")
    FakeFetcher.status = 403
    assert ad._browser_render(SRC.url, SRC.host) is None


def test_per_run_budget(monkeypatch):
    monkeypatch.setenv("APPLYR_BROWSER_FETCH", "1")
    monkeypatch.setenv("APPLYR_BROWSER_FETCH_MAX", "2")
    results = [ad._browser_render(f"https://acme.example/c{i}", "acme.example") for i in range(4)]
    assert [r is not None for r in results] == [True, True, False, False]
    assert len(FakeFetcher.calls) == 2


def test_missing_browser_is_skipped_quietly(monkeypatch):
    monkeypatch.setenv("APPLYR_BROWSER_FETCH", "1")

    class Broken:
        @classmethod
        def fetch(cls, url, **kw):
            raise RuntimeError("Executable doesn't exist")

    monkeypatch.setattr(scrapling.fetchers, "StealthyFetcher", Broken, raising=False)
    jobs, cat, _, _ = ad.generic_html_adapter(SRC)
    assert jobs == [] and cat == "NO_RESULTS"
