"""Contact finder: formats, mailbox checks, people evidence, scoring, drafts, safety. No network."""
from types import SimpleNamespace

import pytest

from core.services.contacts import drafts, fetch, finder, mail_check, patterns, people
from core.services.contacts.job_reader import JobInfo, is_company_host, registrable
from core.services.contacts.people import Person


# ── formats ───────────────────────────────────────────────────────────────────
def test_candidates_put_learned_format_first_and_handle_accents():
    c = patterns.candidates("Dr. José van Dam Jr.", "acme.ai", prefer="flast")
    assert c[0] == ("flast", "jdam@acme.ai") and ("first.last", "jose.dam@acme.ai") in c


def test_learn_format_and_generic_inboxes():
    assert patterns.learn_format([("jane.doe@acme.ai", "Jane Doe"), ("raj.k@acme.ai", "Raj Kumar"),
                                  ("amit.shah@acme.ai", "Amit Shah")]) == ("first.last", 2)
    assert patterns.is_generic("careers@acme.ai") and patterns.is_role_inbox("jobs@acme.ai")
    assert not patterns.is_role_inbox("info@acme.ai") and not patterns.is_generic("jane@acme.ai")
    assert patterns.clean_emails("mail jane@acme.ai, logo@2x.png bob@other.com", "acme.ai") == ["jane@acme.ai"]


# ── mailbox check (fake SMTP server) ──────────────────────────────────────────
class FakeSMTP:
    def __init__(self, accept, catch_all=False):
        self.accept, self.catch_all, self.rcpts = set(accept), catch_all, []

    def ehlo(self, name): return 250, b"hi"
    def helo(self, name): return 250, b"hi"
    def mail(self, sender): return 250, b"ok"

    def rcpt(self, addr):
        self.rcpts.append(addr)
        if self.catch_all or addr in self.accept:
            return 250, b"ok"
        return 550, b"5.1.1 user unknown"

    def quit(self): pass


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    mail_check.clear_cache()
    monkeypatch.setattr(mail_check, "mx_hosts", lambda d: [f"mx.{d}"])
    monkeypatch.setenv("CONTACT_SMTP_CHECKS", "1")
    yield
    mail_check.clear_cache()


def test_check_detects_accept_reject_and_catch_all():
    srv = FakeSMTP({"jane.doe@acme.ai"})
    r = mail_check.check("acme.ai", ["jane.doe@acme.ai", "jdoe@acme.ai"], connect=lambda h: srv)
    assert (r.reachable, r.catch_all) == (True, False)
    assert r.results == {"jane.doe@acme.ai": "accept", "jdoe@acme.ai": "reject"}
    assert srv.rcpts[0].startswith("applyr-")  # catch-all probe first
    mail_check.clear_cache()
    r = mail_check.check("acme.ai", ["x@acme.ai"], connect=lambda h: FakeSMTP(set(), catch_all=True))
    assert r.catch_all is True


def test_check_policy_rejection_is_unknown_and_blocked_port_is_safe():
    class Blocked(FakeSMTP):
        def rcpt(self, a): return 550, b"5.7.1 Service unavailable; client host blocked using Spamhaus"
    r = mail_check.check("acme.ai", ["a@acme.ai"], connect=lambda h: Blocked(set()))
    assert r.results == {"a@acme.ai": "unknown"}
    mail_check.clear_cache()

    def refuse(h):
        raise OSError("port 25 blocked")
    r = mail_check.check("acme.ai", ["a@acme.ai"], connect=refuse)
    assert not r.reachable and r.results == {"a@acme.ai": "unknown"}


def test_find_email_statuses():
    p = Person(name="Jane Doe", role="Engineering Manager")
    ok = lambda d, a: mail_check.check(d, a, connect=lambda h: FakeSMTP({"jdoe@acme.ai"}))
    assert finder.find_email(p, "acme.ai", None, set(), check=ok)["email"] == "jdoe@acme.ai"
    mail_check.clear_cache()
    allyes = lambda d, a: mail_check.check(d, a, connect=lambda h: FakeSMTP(set(), catch_all=True))
    # catch-all and no learned format: no address at all, never a bare guess
    assert finder.find_email(p, "acme.ai", None, set(), check=allyes) == {}
    e = finder.find_email(p, "acme.ai", "first.last", set(), check=allyes)
    assert (e["email"], e["status"]) == ("jane.doe@acme.ai", "unconfirmed")
    mail_check.clear_cache()
    none = lambda d, a: mail_check.check(d, a, connect=lambda h: FakeSMTP(set()))
    assert finder.find_email(p, "acme.ai", None, set(), check=none)["status"] == "invalid"
    p.email = "jane@acme.ai"
    assert finder.find_email(p, "acme.ai", None, {"jane@acme.ai"}, check=none)["status"] == "published"


# ── people and scoring ────────────────────────────────────────────────────────
def test_people_must_appear_on_the_page():
    text = "Our team\nPriya Nair\nHead of Engineering\nJoin us"
    fake = lambda t, u, c: [{"name": "Priya Nair", "role": "Head of Engineering", "quote": "Priya Nair"},
                            {"name": "Made Up Person", "role": "CTO", "quote": "Made Up Person"}]
    got = people.people_on_page(text, "https://acme.ai/team", "Acme", llm=fake)
    assert [p.name for p in got] == ["Priya Nair"] and got[0].role == "Head of Engineering"


def test_heuristic_reader_skips_headings():
    text = "Professional Services\nAlign Talent to Mission Needs\nPriya Nair\nHead of Engineering\nRavi Rao\nTalent Partner"
    got = [(p["name"], p["role"]) for p in people.heuristic_people(text, "u")]
    assert got == [("Priya Nair", "Head of Engineering"), ("Ravi Rao", "Talent Partner")]


def test_scores_follow_the_prd_table():
    info = JobInfo(title="ML Engineer", company="Acme")
    jd = people.score(Person("A B", in_job_post=True), info)
    site_lead = people.score(Person("C D", role="Head of Machine Learning", on_company_site=True), info)
    site_sales = people.score(Person("E F", role="VP Sales", on_company_site=True), info)
    recruiter = people.score(Person("G H", role="Talent Acquisition Partner", on_company_site=True), info)
    assert jd.score >= 70 and site_lead.score == 80 and recruiter.score == 80
    assert site_sales.score < people.GATE  # wrong function: below the gate, falls back


def test_run_end_to_end_with_fakes():
    pages = {
        "https://acme.ai/": "<a href='/team'>Team</a> Contact jobs@acme.ai",
        "https://acme.ai/team": "<p>Priya Nair</p><p>Head of Engineering</p><p>Sam Lee</p><p>VP Sales</p>",
    }
    get = lambda url, **kw: (200, pages[url], url) if url in pages else (404, "", url)
    llm = lambda text, url, company: people.heuristic_people(text, url)
    srv = FakeSMTP({"priya@acme.ai"})
    res = finder.run(JobInfo(title="Software Engineer", company="Acme", domain="acme.ai", text="Build things."),
                     get=get, llm=llm, check=lambda d, a: mail_check.check(d, a, connect=lambda h: srv),
                     search=lambda d, c: [])
    c = res["contact"]
    assert (c["name"], c["email"]["email"], c["email"]["status"]) == ("Priya Nair", "priya@acme.ai", "verified")
    assert c["email"]["draft_allowed"] and res["fallback"] is None


def test_fallback_is_published_inbox_never_a_guess():
    pages = {"https://acme.ai/": "Write to careers@acme.ai", "https://acme.ai/careers": "Open roles"}
    get = lambda url, **kw: (200, pages[url], url) if url in pages else (404, "", url)
    res = finder.run(JobInfo(title="Data Analyst", company="Acme", domain="acme.ai"), get=get,
                     llm=lambda *a: [], check=lambda d, a: mail_check.check(d, a, connect=lambda h: FakeSMTP(set())),
                     search=lambda d, c: [])
    assert res["contact"] is None and res["fallback"]["inbox"]["email"] == "careers@acme.ai"
    assert res["fallback"]["careers_url"] == "https://acme.ai/careers"


def test_suppressed_addresses_are_never_shown():
    pages = {"https://acme.ai/": "careers@acme.ai"}
    get = lambda url, **kw: (200, pages[url], url) if url in pages else (404, "", url)
    res = finder.run(JobInfo(title="x", company="Acme", domain="acme.ai"), get=get, llm=lambda *a: [],
                     suppressed=lambda e: e == "careers@acme.ai", search=lambda d, c: [],
                     check=lambda d, a: mail_check.check(d, a, connect=lambda h: FakeSMTP(set())))
    assert not (res["fallback"] or {}).get("inbox")


# ── drafts ────────────────────────────────────────────────────────────────────
FACTS = {"name": "Dev B", "skills": ["Python", "PyTorch"], "projects": [{"name": "Applyr"}], "experience": [],
         "education": [], "summary": "", "roles": [], "email": ""}


def test_unsupported_claims_are_caught():
    assert drafts.unsupported("I built Applyr in Python with PyTorch.", FACTS, "We use Python.") == []
    assert drafts.unsupported("I cut latency 40% using Kubernetes.", FACTS, "We use Python.") == ["40%", "kubernetes"]


def test_template_and_gmail_link():
    subject, body = drafts.template(FACTS, "Priya Nair", "ML Engineer", "Acme")
    assert body.startswith("Hello Priya,\n\nI'm Dev B. I'm applying for the ML Engineer role at Acme.") and "Applyr" in body and len(body.split()) < 150
    url = drafts.gmail_compose_url("priya@acme.ai", subject, body)
    assert url.startswith("https://mail.google.com/mail/?view=cm") and "to=priya%40acme.ai" in url


# ── safety ────────────────────────────────────────────────────────────────────
def test_only_public_links_and_never_linkedin(monkeypatch):
    assert fetch.check_url("file:///etc/passwd") and fetch.check_url("ftp://x.com")
    assert fetch.check_url("https://www.linkedin.com/in/someone") == "LinkedIn pages are not read"
    assert fetch.check_url("http://127.0.0.1:5000/") and fetch.check_url("http://localhost/")
    assert fetch.check_url("http://169.254.169.254/latest/meta-data")


def test_company_domains():
    assert registrable("careers.acme.co.in") == "acme.co.in" and registrable("www.acme.ai") == "acme.ai"
    assert not is_company_host("boards.greenhouse.io") and is_company_host("acme.ai")
