"""Every job says where it was found (isolated test database)."""
import uuid

import pytest

from tests.conftest import require_isolated_test_db

SITES = {  # id prefix: (name, host, mode)
    "board": ("Databricks", "boards.greenhouse.io", "ATS"),
    "wwr": ("Weworkremotely.Com", "weworkremotely.com", "RSS"),
    "search": ("Wellfound.Com", "wellfound.com", "SEARCH"),
    "backup": ("Icon", "jobs.ashbyhq.com", "SEARCH"),  # a board read through the search backup
}


class World:
    def __init__(self, db):
        self.db, self.tag, self.queries = db, uuid.uuid4().hex[:8], 0
        for key, (name, host, _mode) in SITES.items():
            self.sql("INSERT INTO job_sources (id, name, url, host, enabled, source_type, adapter, created_at, updated_at)"
                     " VALUES (%s,%s,%s,%s,TRUE,'ats','ATSAdapter','2026-01-01','2026-01-01')",
                     (f"{key}-{self.tag}", name, f"https://{host}/{self.tag}/{key}", host))

    def sql(self, q, args=(), fetch=False):
        conn = self.db._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(q, args)
                out = cur.fetchall() if fetch else None
            conn.commit()
            return out
        finally:
            self.db._put_conn(conn)

    def job(self, source="test", duplicate_of=None):
        jid = self.sql("INSERT INTO jobs (title, company, url, source, is_duplicate_of, scraped_at) "
                       "VALUES ('Dev','Co',%s,%s,%s,'2026-12-30T10:00:00+00:00') RETURNING id",
                       (f"https://x.test/{self.tag}/{uuid.uuid4().hex}", source, duplicate_of), fetch=True)[0][0]
        return {"id": jid, "source": source, "is_duplicate_of": duplicate_of}

    def seen(self, job, key, day, url="https://x.test/posting"):
        name, host, mode = SITES[key]
        self.sql("INSERT INTO job_source_attributions (canonical_job_id, source_id, source_name, host, mode, adapter,"
                 " source_url, first_seen_at, last_seen_at) VALUES (%s,%s,%s,%s,%s,'A',%s,%s,%s)",
                 (job["id"], f"{key}-{self.tag}", name, host, mode, url, f"2026-12-{day}T12:00:00+00:00", "2026-12-30"))

    def clean(self):
        self.sql("DELETE FROM jobs WHERE url LIKE %s AND is_duplicate_of IS NOT NULL", (f"%/{self.tag}/%",))
        self.sql("DELETE FROM jobs WHERE url LIKE %s", (f"%/{self.tag}/%",))
        self.sql("DELETE FROM job_sources WHERE id LIKE %s", (f"%-{self.tag}",))


@pytest.fixture
def w():
    world = World(require_isolated_test_db())
    yield world
    world.clean()


def found(job):
    from core.services.found_on import add_found_on
    add_found_on([job])
    return job["found_on"]


def test_one_source(w):
    j = w.job()
    w.seen(j, "board", 30)
    f = found(j)
    assert (f["name"], f["through_search"], f["others"]) == ("Databricks careers page", False, 0)
    assert f["url"] == "https://x.test/posting"
    assert f["first_seen"][:7] == "2026-12"


def test_the_first_place_is_named_and_the_others_are_counted(w):
    j = w.job()
    w.seen(j, "wwr", 29)
    w.seen(j, "board", 28)
    w.seen(j, "board", 30, url="https://x.test/again")  # the same source twice is one place
    w.seen(j, "search", 30)
    f = found(j)
    assert (f["name"], f["others"]) == ("Databricks careers page", 2)


@pytest.mark.parametrize("key,name", [("search", "Wellfound"), ("backup", "Icon careers page")])
def test_found_through_web_search(w, key, name):
    j = w.job()
    w.seen(j, key, 30)
    f = found(j)
    assert (f["name"], f["through_search"]) == (name, True)


@pytest.mark.parametrize("source,name", [
    ("weworkremotely.com", "We Work Remotely"), ("boards.greenhouse.io", "boards.greenhouse.io"),
    ("manual_text", "a pasted job post"), ("uploaded_pdf", "an uploaded file")])
def test_without_a_record_the_stored_site_is_used(w, source, name):
    assert found(w.job(source)) == {"name": name, "through_search": False, "url": None, "first_seen": None, "others": 0}


def test_nothing_known_shows_nothing(w):
    assert found(w.job(None)) is None


def test_a_duplicate_uses_the_main_jobs_record(w):
    main = w.job()
    w.seen(main, "board", 30)
    assert found(w.job(duplicate_of=main["id"]))["name"] == "Databricks careers page"


def test_only_web_links_are_returned(w):
    j = w.job()
    w.seen(j, "board", 30, url="javascript:alert(1)")
    assert found(j)["url"] is None


def test_many_jobs_need_one_query(w, monkeypatch):
    from core.services.found_on import add_found_on
    jobs = [w.job() for _ in range(12)]
    for j in jobs:
        w.seen(j, "board", 30)
    add_found_on([w.job()])  # the shared database client sets itself up on first use
    opened = []
    real = type(w.db)._conn
    monkeypatch.setattr(type(w.db), "_conn", lambda self: opened.append(1) or real(self))
    add_found_on(jobs)
    assert all(j["found_on"]["name"] == "Databricks careers page" for j in jobs)
    assert len(opened) == 1


def test_the_job_endpoints_return_it(w, monkeypatch):
    import ui.app as webapp
    monkeypatch.setattr(webapp.limiter, "enabled", False)
    j = w.job()
    w.seen(j, "board", 30)
    c = webapp.app.test_client()
    listed = [x for x in c.get("/api/jobs?show_hidden=1&page_size=100").get_json()["jobs"] if x["id"] == j["id"]]
    assert listed and listed[0]["found_on"]["name"] == "Databricks careers page"
    assert c.get(f"/api/jobs/{j['id']}").get_json()["job"]["found_on"]["name"] == "Databricks careers page"
    row = c.get(f"/api/jobs/{j['id']}/sources").get_json()["sources"][0]
    assert (row["label"], row["through_search"]) == ("Databricks careers page", False)
