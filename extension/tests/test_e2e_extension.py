"""End-to-end test: loads the real unpacked extension into Chromium with
Playwright, serves fake application forms plus a stub Applyr backend (fake
data only), and checks what the extension fills, attaches, skips and learns.

Run:  python -m pytest extension/tests/test_e2e_extension.py -q
Needs Playwright's Chromium (python -m playwright install chromium), or set
PLAYWRIGHT_CHROMIUM_PATH to another Chromium build's chrome executable.
"""
import json
import os
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

sync_api = pytest.importorskip("playwright.sync_api")

EXT_DIR = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).resolve().parent / "fixtures"
FAKE_PDF = b"%PDF-1.4\n% fake resume for tests\n%%EOF\n"

PROFILE = {
    "success": True,
    "profile": {
        "personal": {
            "name": "Test Candidate",
            "email": "candidate@example.com",
            "phone": "+91 90000 00000",
            "linkedin": "https://www.linkedin.com/in/test-candidate",
            "github": "https://github.com/test-candidate",
            "city": "Pune",
        }
    },
}
PARSED = {
    "success": True,
    "parse_status": "success",
    "parsed_json": {"experience": [{"company": "Example Labs", "title": "ML Intern", "end_date": "Present"}], "education": []},
}
RESUME = {"success": True, "resume": {"id": 7, "filename": "Test_Candidate_Resume.pdf"}, "status": "READY"}


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass

    def _send(self, body, ctype="application/json", status=200):
        data = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def do_GET(self):
        p = self.path.split("?")[0]
        if p == "/api/profile":
            return self._send(PROFILE)
        if p == "/api/resume/parsed":
            return self._send(PARSED)
        if p == "/api/resume":
            return self._send(RESUME)
        if p == "/api/resume/file/7":
            return self._send(FAKE_PDF, "application/pdf")
        if p.startswith("/fixtures/"):
            f = FIXTURES / p[len("/fixtures/"):]
            if f.is_file() and f.parent == FIXTURES:
                return self._send(f.read_bytes(), "text/html; charset=utf-8")
        self._send({"error": "not found"}, status=404)


@pytest.fixture(scope="module")
def server():
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    t = threading.Thread(target=httpd.serve_forever, daemon=True)
    t.start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()


@pytest.fixture(scope="module")
def browser(server, tmp_path_factory):
    with sync_api.sync_playwright() as pw:
        ctx = pw.chromium.launch_persistent_context(
            str(tmp_path_factory.mktemp("profile")),
            channel="chromium",
            headless=True,
            executable_path=os.getenv("PLAYWRIGHT_CHROMIUM_PATH") or None,
            args=[f"--disable-extensions-except={EXT_DIR}", f"--load-extension={EXT_DIR}"],
        )
        sw = ctx.service_workers[0] if ctx.service_workers else ctx.wait_for_event("serviceworker")
        sw.evaluate("(url) => chrome.storage.sync.set({ backendUrl: url })", server)
        yield ctx, sw
        ctx.close()


def fill(sw, page):
    """Runs the extension's own fill path for this tab, as the popup button does."""
    page.bring_to_front()
    return sw.evaluate(
        """async (url) => {
            const [tab] = await chrome.tabs.query({ url: url.split('#')[0], active: true });
            return await fillTab(tab);
        }""",
        page.url,
    )


def outline(page, selector):
    return page.eval_on_selector(selector, "el => el.style.outline")


def test_fills_label_form_and_learns(browser, server):
    ctx, sw = browser
    page = ctx.new_page()
    page.goto(f"{server}/fixtures/label-form.html")

    r = fill(sw, page)
    assert r["ok"], r
    s = r["summary"]
    assert page.input_value("#first_name") == "Test"
    assert page.input_value("#last_name") == "Candidate"
    assert page.input_value("#email") == "candidate@example.com"
    assert page.input_value("#phone") == "+91 90000 00000"
    assert page.input_value("#li") == "https://www.linkedin.com/in/test-candidate"
    assert page.input_value("#already") == "Typed by me", "never overwrites what is there"
    assert page.input_value("#ref") == "", "a referrer is someone else"
    assert page.input_value("#pw") == ""
    assert not page.is_checked("#consent"), "never ticks consent boxes"
    assert page.eval_on_selector("#resume", "el => el.files.length && el.files[0].name") == "Test_Candidate_Resume.pdf"
    assert page.eval_on_selector("#cover", "el => el.files.length") == 0, "resume never goes in the cover letter box"
    assert s["resumeAttached"] is True
    assert "rgb(22, 163, 74)" in outline(page, "#email")
    needs = " | ".join(s["needsYou"])
    assert "authorized to work" in needs and "visa sponsorship" in needs and "Notice period" in needs
    assert "rgb(220, 38, 38)" in outline(page, "#notice")
    assert page.evaluate("window.__submitted === true") is False, "never submits"

    # The user answers the questions Applyr didn't know; the extension remembers them.
    page.select_option("#auth", label="Yes")
    page.check("input[name=sponsor][value=no]")
    page.fill("#notice", "30")
    page.click("h1")  # blur
    page.fill("#ref", "A Friend")
    page.click("h1")
    page.wait_for_timeout(300)
    answers = sw.evaluate("async () => (await chrome.storage.local.get({ answers: {} })).answers")
    questions = {a["question"]: a["value"] for a in answers.values()}
    assert questions.get("Notice period (in days) *") == "30"
    assert questions.get("Are you legally authorized to work in India? *") == "Yes"
    assert questions.get("Will you now or in the future require visa sponsorship? *") == "No"
    assert not any("mail" in q.lower() or "name" == q.lower() for q in questions), "profile fields are not copied into saved answers"
    assert not any("password" in q.lower() for q in questions)

    # Next application: the same questions fill from the saved answers.
    page2 = ctx.new_page()
    page2.goto(f"{server}/fixtures/label-form.html")
    r2 = fill(sw, page2)
    assert r2["ok"], r2
    assert page2.input_value("#notice") == "30"
    assert page2.eval_on_selector("#auth", "el => el.options[el.selectedIndex].text") == "Yes"
    assert page2.is_checked("input[name=sponsor][value=no]")
    assert "rgb(37, 99, 235)" in outline(page2, "#notice")
    assert r2["summary"]["needsYou"] == []
    assert page2.evaluate("window.__submitted === true") is False
    page.close()
    page2.close()


def test_sibling_labels_and_framework_inputs(browser, server):
    ctx, sw = browser
    page = ctx.new_page()
    page.goto(f"{server}/fixtures/sibling-form.html")
    r = fill(sw, page)
    assert r["ok"], r
    assert page.input_value("input[name=name]") == "Test Candidate"
    assert page.input_value("input[name=email]") == "candidate@example.com"
    assert page.input_value("input[name=org]") == "Example Labs"
    assert page.input_value("input[name='urls[GitHub]']") == "https://github.com/test-candidate"
    assert page.input_value("textarea[name=why]") == "", "no made-up essay answers"
    state = page.evaluate("window.__state")
    assert state["name"] == "Test Candidate" and state["email"] == "candidate@example.com", "the page's own state saw the change"
    page.close()


def test_backend_down_still_uses_saved_answers(browser, server):
    ctx, sw = browser
    sw.evaluate("async () => { await chrome.storage.sync.set({ backendUrl: 'http://127.0.0.1:9' }); cache = null; }")
    try:
        page = ctx.new_page()
        page.goto(f"{server}/fixtures/label-form.html")
        r = fill(sw, page)
        assert r["ok"], r
        assert "Can't reach Applyr" in (r["warning"] or "")
        assert page.input_value("#email") == ""
        assert page.input_value("#notice") == "30", "saved answers work offline"
        page.close()
    finally:
        sw.evaluate("async (url) => { await chrome.storage.sync.set({ backendUrl: url }); cache = null; }", server)
