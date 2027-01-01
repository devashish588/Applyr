"""Startups that just raised money: reading the news, saving rounds once, and writing to the founder."""
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest

import db.db_client as dbc
from core.services import funded_startups as fs
from core.services import funding_news as fn
from core.services.contacts import drafts, finder, linkedin, store
from tests.conftest import require_isolated_test_db


@pytest.mark.parametrize("title,company,amount,stage", [  # real headlines, December 2026
    ("Exclusive: ProcMart raises Rs 50 Cr from Fundamentum and Alteria Capital", "ProcMart", "Rs 50 Cr", None),
    ("Homecare startup KleeNest raises $2.4 Mn led by Sharrp Ventures", "KleeNest", "$2.4 Mn", None),
    ("Roots Ventures leads $2.5 Mn seed round in fintech startup Tradomate", "Tradomate", "$2.5 Mn", "Seed"),
    ("Unilever Ventures leads Rs 15 Cr seed round in Mainrōse", "Mainrōse", "Rs 15 Cr", "Seed"),
    ("Metafin raises Rs 150 Cr in Series B round led by Lightrock", "Metafin", "Rs 150 Cr", "Series B"),
    ("Exclusive: Uppercase raises fresh funds from Equentis, India Accelerator", "Uppercase", None, None),
    ("Former Flipkart Exec Anil Goteti’s Scapia Raises $9 Mn In Seed Funding", "Scapia", "$9 Mn", "Seed"),
    ("[Update] Exclusive: Increff Bags $12 Mn Led By Premji Invest, TVS Capital", "Increff", "$12 Mn", None),
    ("Ice cream brand Hocco raises Rs 460 Cr from Sofina", "Hocco", "Rs 460 Cr", None)])
def test_headlines_about_a_round(title, company, amount, stage):
    got = fn.read_headline(title)
    assert (got["company"], got["amount"], got["round"]) == (company, amount, stage)


@pytest.mark.parametrize("title", [
    "SaaS Funding Slumps 60% YoY To $520 Mn In 2026", "Indian AI Raised $1.7 Bn in 2026—And Left Most Startups Out in the Cold",
    "MoveInSync files DRHP for Rs 320 Cr IPO; Nexus, Inventus and others to sell shares", "Spinny’s Revenue Jumps 25% YoY To ₹5,820 Cr In FY26",
    "Honasa buys 26% stake more in Couch Commerce for Rs 85 cr", "Epiq Capital Marks Final Close Of Its $225 Mn Fund II",
    "Update: Dvar AI set to raise maiden $6 Mn round co-led by General Catalyst", "IIT Guwahati, NABARD set up Rs 2.75 Cr fund for Northeast startups",
    "Funding and acquisitions in Indian startups this week [Dec 21- Dec 26]"])
def test_other_money_news_is_left_out(title):
    assert fn.read_headline(title) is None


@pytest.mark.parametrize("text,founders", [
    ("Founded in 2022 by Sumit Batra and Jatin Mahendru, KleeNest develops products.", ["Sumit Batra", "Jatin Mahendru"]),
    ("Founded by Vivekananda Hallekere, Anil G and Varun Agni, Bounce makes scooters.", ["Vivekananda Hallekere", "Anil G", "Varun Agni"]),
    ("Founded in 2023 by CEO Ritvik Dashora and COO Satyam Upadhyay. Dashora said so.", ["Ritvik Dashora", "Satyam Upadhyay"]),
    ("Drivers4Me cofounder and CEO Rajarshi Nag said the capital will help.", ["Rajarshi Nag"]),
    ("Its backers include WhiteOak Capital CEO Aashish Sommaiyaa and Yash Raj Films CEO Akshaye Widhani.", []),
    ("The startup was founded by IIT Madras alumni.", [])])
def test_founders_are_only_who_the_article_says(text, founders):
    assert fn.read_article(text, "Drivers4Me")["founders"] == founders


def test_city_and_round_come_from_the_first_lines():
    a = fn.read_article("Bengaluru-based fintech startup X has raised $2 million in a seed funding round led by Belgium-based Sofina and angel investors.", "X")
    assert (a["city"], a["round"]) == ("Bengaluru", "Seed")
    assert fn.read_article("X raised money from Belgium-based Sofina and angel investors.", "X") == {"founders": [], "round": None, "city": None}


def _rss(title, when, body="", url="https://news.example/a"):
    return (f"<rss><channel><item><title>{title}</title><link>{url}</link><description><![CDATA[<p>{body}</p>]]></description>"
            f"<pubDate>{when.strftime('%a, %d %b %Y %H:%M:%S +0000')}</pubDate></item></channel></rss>")


def test_the_tracker_table():
    html = ('<table><tbody><tr><td>28 Dec 2026</td><td><a href="/ai-news/u">UNMANND</a><div>Bengaluru</div></td><td>$5 million</td>'
            '<td>Seed</td><td>Accel</td><td>defence drone</td></tr><tr><td>soon</td><td>X</td><td></td><td></td><td></td><td></td></tr></tbody></table>')
    got = fn.read_tracker(html, "https://aim.example/trackers/x")
    assert len(got) == 1 and (got[0]["company"], got[0]["city"], got[0]["amount"], got[0]["url"]) == \
        ("UNMANND", "Bengaluru", "$5 million", "https://aim.example/ai-news/u")


@pytest.fixture
def world(monkeypatch):
    client = require_isolated_test_db()
    monkeypatch.setattr(dbc, "_db_instance", client)
    import ui.app as webapp
    monkeypatch.setattr(webapp, "REQUIRE_AUTH", True)
    monkeypatch.setattr(webapp.limiter, "enabled", False)
    monkeypatch.setattr(linkedin, "find", lambda company, name="": {"contact": None, "people": []})
    monkeypatch.setitem(fs._state, "at", 0.0)

    def sql(q, args=(), fetch=False):
        conn = client._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(q, args)
                rows = cur.fetchall() if fetch else None
            conn.commit()
            return rows
        finally:
            client._put_conn(conn)
    sql("DELETE FROM funding_rounds")
    me = sql("INSERT INTO users (google_sub, email, name) VALUES (%s,'f@x.test','Me') RETURNING id", (uuid.uuid4().hex,), True)[0][0]
    c = webapp.app.test_client()
    with c.session_transaction() as s:
        s["user_id"] = me
    yield SimpleNamespace(sql=sql, me=me, c=c)
    sql("DELETE FROM funding_rounds")
    sql("DELETE FROM jobs WHERE company = 'Klee Nest'")
    sql("DELETE FROM users WHERE id = %s", (me,))


def _r(company="KleeNest", hours=10, **k):
    return {"company": company, "amount": "$2 Mn", "round": None, "investors": None, "city": None, "sector": None, "founders": [],
            "announced_at": datetime.now(timezone.utc) - timedelta(hours=hours), "source": "Entrackr", "url": "https://e.example/1", **k}


def test_windows_and_one_entry_per_round(world, monkeypatch):
    monkeypatch.setattr(fs, "refresh", lambda *a, **k: 0)
    fs.save([_r(), _r("Two Days", 30), _r("Week", 100), _r("Old", 24 * 40), _r("Tomorrow", -48)])
    assert fs.save([_r("Klee-Nest", 2, source="Inc42", url="https://i.example/2", round="Seed", founders=["Sumit Batra"], amount="₹20 Cr")]) == 0
    got = {h: world.c.get(f"/api/funded?hours={h}").get_json() for h in (24, 48, 168)}
    assert [[r["company"] for r in got[h]["rounds"]] for h in (24, 48, 168)] == [["KleeNest"], ["KleeNest", "Two Days"], ["KleeNest", "Two Days", "Week"]]
    k = got[24]["rounds"][0]
    assert (k["amount"], k["round"], k["founders"], [s["name"] for s in k["sources"]]) == ("$2 Mn", "Seed", ["Sumit Batra"], ["Entrackr", "Inc42"])
    assert got[24]["counts"] == {"24": 1, "48": 2, "168": 3}
    assert world.c.get("/api/funded?hours=5").status_code == 400


def test_its_open_jobs_in_applyr_are_listed(world, monkeypatch):
    monkeypatch.setattr(fs, "refresh", lambda *a, **k: 0)
    fs.save([_r()])
    for title, flags in (("Sales Head", '["Not one of your target roles"]'), ("AI Engineer", "[]")):
        world.sql("WITH j AS (INSERT INTO jobs (title, company, url, source, status, scraped_at) VALUES (%s,'Klee Nest',%s,'t','found','2026-12-30') RETURNING id) "
                  "INSERT INTO user_jobs (user_id, job_id, fit_flags) SELECT %s, id, %s FROM j", (title, f"https://x.example/{uuid.uuid4().hex}", world.me, flags))
    roles = world.c.get("/api/funded?hours=24").get_json()["rounds"][0]["roles"]
    assert [(r["title"], r["fits"]) for r in roles] == [("AI Engineer", True), ("Sales Head", False)]


def test_news_is_read_once_an_hour_and_a_broken_site_is_named(world, monkeypatch):
    asked = []
    def get(url):
        asked.append(url)
        if "inc42" in url:
            return 503, "", "HTTP_ERROR"
        if "entrackr" in url:
            return 200, _rss("Homecare startup KleeNest raises $2.4 Mn", datetime.now(timezone.utc) - timedelta(hours=3)), None
        return 200, "<rss><channel/></rss>", None
    monkeypatch.setattr("core.services.job_source_adapters._http_get", get)
    first, again = (world.c.get("/api/funded?hours=24").get_json() for _ in range(2))
    assert [r["company"] for r in first["rounds"]] == ["KleeNest"] and first["not_read"] == ["Inc42"] == again["not_read"]
    assert len(asked) == len(fs.SOURCES)


def test_the_founder_in_the_news_becomes_the_contact_and_the_email_is_about_the_funding(world, monkeypatch):
    class Now:  # run the search in the request instead of a thread
        def __init__(self, target, args, kwargs, daemon): self.go = lambda: target(*args, **kwargs)
        def start(self): self.go()
    monkeypatch.setattr(fs.threading, "Thread", Now)
    real = finder.run
    monkeypatch.setattr(finder, "run", lambda info, **k: real(info, get=lambda *a, **b: (404, "", ""), llm=lambda *a: [], search=lambda *a: [], **k))
    monkeypatch.setattr(finder, "resolve_domain", lambda info: info)
    monkeypatch.setattr(fs, "refresh", lambda *a, **k: 0)
    monkeypatch.setattr("core.ai.gateway.get_ai_gateway", lambda: 1 / 0)
    fs.save([_r(founders=["Sumit Batra"], round="Seed")])
    rid = world.c.get("/api/funded?hours=24").get_json()["rounds"][0]["id"]
    sid = world.c.post(f"/api/funded/{rid}/contact").get_json()["id"]
    got = world.c.get(f"/api/contact-searches/{sid}").get_json()
    who = got["result"]["contact"]
    assert world.c.post(f"/api/funded/{rid}/contact", json={"domain": "linkedin.com"}).status_code == 400
    assert got["status"] == "done" and who["name"] == "Sumit Batra" and who["evidence"][0]["source_url"] == "https://e.example/1"
    assert who["linkedin"]["note"].count("KleeNest") == 1
    assert world.c.get("/api/funded?hours=24").get_json()["rounds"][0]["search_id"] == sid  # found again on the next visit
    world.sql("INSERT INTO contact_emails (contact_id, email, status) VALUES (%s,'sumit@kleenest.test','published')", (who["id"],))
    d = world.c.post(f"/api/contacts/{who['id']}/draft").get_json()
    assert "KleeNest raised $2 Mn in its Seed round" in d["body"] and d["body"].startswith("Hello Sumit,") and "role at" not in d["body"]


def test_the_funding_email_claims_no_open_role_and_only_true_facts():
    facts = {"name": "Priya", "skills": ["Python"], "projects": [], "education": [], "roles": ["ai engineer"]}
    subject, body = drafts.funding_template(facts, "Sumit Batra", "KleeNest", {"amount": None, "round": "Seed"})
    assert "I read that KleeNest raised a new round." in body and "considered for AI Engineer work" in body
    assert subject == "Joining KleeNest after your funding: Priya"


def test_a_run_goes_on_when_the_news_cannot_be_saved(monkeypatch):
    monkeypatch.setattr(fs, "refresh", lambda **k: 1 / 0)
    assert fs.after_run() == 0
