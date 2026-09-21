"""
Phase 43 — server-side library pagination: contract, order, counts, edges.

- DB parts run on the isolated TEST database only (require_isolated_test_db
  is fail-closed: unusable TEST DB skips, NEVER production).
- Universe: canonical + visible rows; duplicates/hidden excluded per
  active-library semantics; filters apply BEFORE pagination; stable
  scraped_at DESC, id DESC ordering; exact COUNT from the same predicates.
"""
import uuid

import pytest

from tests.conftest import require_isolated_test_db


def _client():
    return require_isolated_test_db()


def _exec(client, sql, args=None):
    conn = client._conn()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args) if args is not None else cur.execute(sql)
        conn.commit()
    finally:
        client._put_conn(conn)


def _seed(client, marker, n, **kw):
    """Seed n canonical visible rows, strictly newest-first (i=0 newest)."""
    from datetime import datetime, timedelta
    urls = []
    base = datetime(2026, 6, 30, 0, 0, 0)
    for i in range(n):
        url = f"https://pg.io/{marker}/job-{i}"
        _exec(client,
              "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at, exp_min_years, hidden_at)"
              " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
              (kw.get("title", f"Role {i} {marker}"), kw.get("company", "Acme"), "Remote", url,
               kw.get("jd_text", "Python role"), "test", (base - timedelta(minutes=i)).isoformat(),
               kw.get("exp_min_years"), kw.get("hidden_at")))
        urls.append(url)
    return urls


def _wipe(client, marker):
    _exec(client, "DELETE FROM jobs WHERE url LIKE %s", (f"%{marker}%",))


def _one(client, sql, args=None):
    conn = client._conn()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args) if args is not None else cur.execute(sql)
            return cur.fetchone()
    finally:
        client._put_conn(conn)


def _api_page(client, **params):
    """Exercise the real endpoint contract via Flask test client.

    get_db is pointed at the isolated TEST client, so the endpoint executes
    its real SQL (pagination, validation, counts) without touching prod.
    """
    import ui.app as appmod
    import unittest.mock as _mock
    with _mock.patch.object(appmod, "get_db", return_value=client):
        appmod.app.config["TESTING"] = True
        tc = appmod.app.test_client()
        qs = "&".join(f"{k}={v}" for k, v in params.items())
        return tc.get(f"/api/jobs?{qs}" if qs else "/api/jobs")


# NOTE: the shared TEST database may hold leftover rows from killed runs;
# these tests therefore scope every assertion by unique marker query.
# 1/2. defaults: page=1, page_size=100 compatible (existing callers unchanged)
def test_defaults_page_one_size_hundred():
    client = _client()
    marker = f"pg-{uuid.uuid4().hex[:8]}"
    try:
        urls = _seed(client, marker, 5)
        pg = client.get_jobs_page(q=marker)
        assert pg["page"] == 1 and pg["page_size"] == 100
        assert {j["url"] for j in pg["jobs"]} == set(urls) and pg["filtered_total"] == 5
    finally:
        _wipe(client, marker)


# 3/4/9. custom page + continuation; 8. has_previous
def test_custom_page_continuation():
    client = _client()
    marker = f"pg-{uuid.uuid4().hex[:8]}"
    try:
        urls = _seed(client, marker, 65)
        # newest-first: seed order already matches ORDER BY scraped_at DESC
        expect = list(urls)
        p1 = client.get_jobs_page(q=marker, page=1, page_size=30)
        p2 = client.get_jobs_page(q=marker, page=2, page_size=30)
        p3 = client.get_jobs_page(q=marker, page=3, page_size=30)
        assert [j["url"] for j in p1["jobs"]] == expect[:30]
        assert [j["url"] for j in p2["jobs"]] == expect[30:60]
        assert [j["url"] for j in p3["jobs"]] == expect[60:65]
        assert len(set([j["url"] for j in p1["jobs"] + p2["jobs"] + p3["jobs"]])) == 65
    finally:
        _wipe(client, marker)


# 5/6/7/19. exact total, total_pages, has_next/prev, count consistency
def test_counts_and_navigation_flags():
    client = _client()
    marker = f"pg-{uuid.uuid4().hex[:8]}"
    try:
        _seed(client, marker, 73, title=f"Counted Role {marker}")
        r = _api_page(client, q=marker, page_size=30)
        assert r.status_code == 200
        body = r.get_json()
        assert body["filtered_total"] == 73
        assert body["total_pages"] == 3
        assert body["has_next"] is True and body["has_previous"] is False
        assert body["page"] == 1 and body["page_size"] == 30
        r0 = _api_page(client, q=marker)
        b0 = r0.get_json()
        assert b0["page_size"] == 100 and b0["filtered_total"] == 73  # default preserves existing callers
        r2 = _api_page(client, q=marker, page=3, page_size=30)
        b2 = r2.get_json()
        assert len(b2["jobs"]) == 13 and b2["has_next"] is False and b2["has_previous"] is True
        assert client.count_jobs_filtered(q=marker, canonical_only=True) == 73
        assert "total_library" in b2 and "total" in b2 and "visible" in b2
    finally:
        _wipe(client, marker)


# 10. page beyond final handled safely (empty page, honest meta)
def test_page_beyond_final():
    client = _client()
    marker = f"pg-{uuid.uuid4().hex[:8]}"
    try:
        urls = _seed(client, marker, 5)
        pg = client.get_jobs_page(q=marker, page=99, page_size=30)
        assert pg["jobs"] == [] and pg["filtered_total"] == 5
        r = _api_page(client, q=marker, page=99)
        assert r.status_code == 200 and r.get_json()["jobs"] == []
        assert r.get_json()["filtered_total"] == 5
        assert {j["url"] for j in client.get_jobs_page(q=marker)["jobs"]} == set(urls)
    finally:
        _wipe(client, marker)


# 18. validation: bad page/page_size rejected or clamped per contract
def test_page_validation():
    client = _client()
    for params, code in [({"page": "0"}, 400), ({"page": "-2"}, 400),
                         ({"page": "abc"}, 400), ({"page_size": "0"}, 400),
                         ({"page_size": "101"}, 400), ({"page_size": "xyz"}, 400)]:
        r = _api_page(client, **params)
        assert r.status_code == code, params
    r = _api_page(client, page=1, page_size=30)
    assert r.status_code == 200 and r.get_json()["page_size"] == 30


# 11/12/13. filters before pagination; hidden excluded; canonical-only
def test_filters_hidden_canonical_before_pagination():
    client = _client()
    marker = f"pg-{uuid.uuid4().hex[:8]}"
    try:
        for i in range(40):
            _exec(client, "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at, exp_min_years, hidden_at, canonical_id, is_duplicate_of) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                  (f"MatchMe Role {i}", "Acme", "Remote", f"https://pg.io/{marker}/m-{i}", "3 years exp", "test", "2026-06-01T00:00:00", 3.0, None, f"canon-{marker}-{i}", None))
        # hidden family member + duplicate observation
        _exec(client, "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at, exp_min_years, hidden_at, canonical_id) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
              ("MatchMe Hidden", "Acme", "Remote", f"https://pg.io/{marker}/h", "3 years exp", "test", "2026-06-02T00:00:00", 3.0, "2026-01-01T00:00:00+00:00", f"canon-{marker}-h"))
        _exec(client, "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at, exp_min_years, canonical_id, is_duplicate_of) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
              ("MatchMe Dup", "Acme", "Remote", f"https://pg.io/{marker}/d", "3 years exp", "test", "2026-06-03T00:00:00", 3.0, f"canon-{marker}-d", "999"))
        pg = client.get_jobs_page(q="MatchMe", experience="intermediate", page=1, page_size=30)
        urls = {j["url"] for j in pg["jobs"]}
        assert f"https://pg.io/{marker}/h" not in urls
        assert f"https://pg.io/{marker}/d" not in urls
        assert pg["filtered_total"] == 40
        assert len(pg["jobs"]) == 30
    finally:
        _wipe(client, marker)


# 14. stable ordering across pages (scraped_at DESC, id DESC tiebreak)
def test_stable_ordering():
    client = _client()
    marker = f"pg-{uuid.uuid4().hex[:8]}"
    try:
        for i in range(35):
            _exec(client, "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                  (f"Stable {i}", "Acme", "Remote", f"https://pg.io/{marker}/s-{i}", "x", "test", "2026-06-01T00:00:00"))
        p1 = [j["url"] for j in client.get_jobs_page(page=1, page_size=30)["jobs"] if marker in j["url"]]
        p2 = [j["url"] for j in client.get_jobs_page(page=2, page_size=30)["jobs"] if marker in j["url"]]
        assert len(p1) + len(p2) == 35 and len(set(p1) & set(p2)) == 0
        # rerun: identical order
        q1 = [j["url"] for j in client.get_jobs_page(page=1, page_size=30)["jobs"] if marker in j["url"]]
        assert q1 == p1
    finally:
        _wipe(client, marker)


# 15. q + experience combined
def test_combined_filters():
    client = _client()
    marker = f"pg-{uuid.uuid4().hex[:8]}"
    try:
        _seed(client, marker, 3, title="Combo Python", jd_text="5 years exp")
        _exec(client, "UPDATE jobs SET exp_min_years=5.0 WHERE url LIKE %s", (f"%{marker}%",))
        got = client.get_jobs_page(q="Combo", experience="senior", page=1, page_size=30)
        assert got["filtered_total"] == 3 and len(got["jobs"]) == 3
        got2 = client.get_jobs_page(q="Combo", experience="fresher", page=1, page_size=30)
        assert got2["filtered_total"] == 0 and got2["jobs"] == []
    finally:
        _wipe(client, marker)


# 16/20/21. empty result; hide/unhide move counts; existing compat (total_library)
def test_empty_and_hide_counts_and_compat():
    client = _client()
    marker = f"pg-{uuid.uuid4().hex[:8]}"
    try:
        r = _api_page(client, q="NoSuchJobXYZ123")
        b = r.get_json()
        assert r.status_code == 200 and b["jobs"] == [] and b["filtered_total"] == 0
        assert b["total_pages"] == 0 and b["has_next"] is False and b["has_previous"] is False
        assert "total_library" in b and "total" in b and "visible" in b
        urls = _seed(client, marker, 2)
        jid = _one_id(client, urls[0])
        client.set_job_hidden(jid, True)
        assert client.get_jobs_page(page=1, page_size=30)["filtered_total"] >= 0
        mine_hidden = client.count_jobs_filtered(canonical_only=True)
        client.set_job_hidden(jid, False)
        assert client.count_jobs_filtered(canonical_only=True) == mine_hidden + 1
    finally:
        _wipe(client, marker)


def _one_id(client, url):
    conn = client._conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT id FROM jobs WHERE url=%s", (url,))
            return cur.fetchone()[0]
    finally:
        client._put_conn(conn)


# 17. DATA CONSISTENCY: 150 visible canonical jobs; targets beyond row 100
# reachable; first-100 non-matches present; matches on page 2+; hidden +
# duplicates present. Direct regression guard for the original complaint
# (jobs 101-503 unreachable).
def test_consistency_fixture_beyond_100():
    client = _client()
    marker = f"big-{uuid.uuid4().hex[:8]}"
    try:
        # 120 old matching rows (beyond any 100-cap window) + 40 newest noise
        for i in range(120):
            _exec(client, "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at, exp_min_years) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                  (f"FixtureMatch Role {i}", "Acme", "Remote", f"https://pg.io/{marker}/old-{i}",
                   "Python role needs 3 years", "test", f"2020-02-01T00:{i // 60:02d}:{i % 60:02d}", 3.0))
        for i in range(40):
            _exec(client, "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                  (f"ZZZ Noise {i}", "Acme", "Remote", f"https://pg.io/{marker}/noise-{i}", "x", "test", "2026-07-01T00:00:00"))
        # one hidden matching family member + one duplicate observation
        hid = _one(client, "SELECT id FROM jobs WHERE url=%s", (f"https://pg.io/{marker}/old-0",))[0]
        client.set_job_hidden(hid, True)
        _exec(client, "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at, canonical_id, is_duplicate_of) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
              ("FixtureMatch Dup", "Acme", "Remote", f"https://pg.io/{marker}/dup", "Python role needs 3 years",
               "test", "2026-07-02T00:00:00", f"canon-{marker}", str(hid)))
        # page 1: only matching active jobs (noise excluded despite recency)
        p1 = client.get_jobs_page(q="FixtureMatch", experience="intermediate", page=1, page_size=30)
        assert p1["filtered_total"] == 119
        assert len(p1["jobs"]) == 30
        assert all("FixtureMatch" in (j["title"] or "") for j in p1["jobs"])
        # page 2/4: continuation with no overlap, stable across reruns
        p2 = client.get_jobs_page(q="FixtureMatch", experience="intermediate", page=2, page_size=30)
        p4 = client.get_jobs_page(q="FixtureMatch", experience="intermediate", page=4, page_size=30)
        assert len(p2["jobs"]) == 30 and len(p4["jobs"]) == 29
        u1 = {j["url"] for j in p1["jobs"]}
        assert not (u1 & {j["url"] for j in p2["jobs"]})
        again = client.get_jobs_page(q="FixtureMatch", experience="intermediate", page=2, page_size=30)
        assert [j["url"] for j in again["jobs"]] == [j["url"] for j in p2["jobs"]]
        # hidden + duplicate never appear
        all_urls = set()
        for pg in range(1, 5):
            all_urls |= {j["url"] for j in client.get_jobs_page(q="FixtureMatch", experience="intermediate", page=pg, page_size=30)["jobs"]}
        assert f"https://pg.io/{marker}/old-0" not in all_urls
        assert f"https://pg.io/{marker}/dup" not in all_urls
        assert len(all_urls) == 119
    finally:
        _wipe(client, marker)


# Step 12. skills honesty: a skill term present ONLY in jd_text matches q,
# proving the "skills" placeholder word is backed by jd_text search.
def test_skill_term_in_description_matches():
    client = _client()
    marker = f"sk-{uuid.uuid4().hex[:8]}"
    try:
        _exec(client, "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at) VALUES (%s,%s,%s,%s,%s,%s,%s)",
              ("Generalist", "Acme", "Remote", f"https://pg.io/{marker}/a",
               "We need someone fluent in Quetzalcoatl Query Language for ETL", "test", "2026-06-01T00:00:00"))
        got = client.get_jobs_page(q="quetzalcoatl", page=1, page_size=30)
        assert got["filtered_total"] >= 1
        assert f"https://pg.io/{marker}/a" in {j["url"] for j in got["jobs"]}
    finally:
        _wipe(client, marker)


# 23-35. frontend contract markers (file-content, repo convention).
def test_frontend_pagination_contract():
    from pathlib import Path
    repo = Path(__file__).parent.parent
    discover = (repo / "frontend" / "src" / "pages" / "discover-jobs.tsx").read_text(encoding="utf-8", errors="ignore")
    # 23/24. pager + prev/next controls (shared Pagination component)
    assert "Pagination" in discover and "onPageChange" in discover
    assert 'aria-label="Previous"' in (repo / "frontend" / "src" / "components" / "ui" / "pagination.tsx").read_text(encoding="utf-8", errors="ignore")
    # 25/26. boundaries handled by component (disabled states)
    assert "disabled={page <= 1}" in (repo / "frontend" / "src" / "components" / "ui" / "pagination.tsx").read_text(encoding="utf-8", errors="ignore")
    # 27/28/30. page in URL, resets on q/experience change
    assert '"page"' in discover or "'page'" in discover
    assert 'delete("page")' in discover
    # 29. experience select present with all bands
    assert "Not specified" in discover
    # 31. refresh preserves state via URL params
    assert "useSearchParams" in discover
    # 32. hide refetches through shared invalidation (prefix ["jobs"] covers paged keys)
    hooks = (repo / "frontend" / "src" / "hooks" / "use-jobs.ts").read_text(encoding="utf-8", errors="ignore")
    assert 'invalidateQueries({ queryKey: ["jobs"] })' in hooks
    # 33. no client-side slice truncation of the server page
    assert "slice(0, 30)" not in discover
    # 34. range + filtered-total count text
    assert "matching filters" in discover or "matching jobs" in discover
    assert "filteredTotal" in discover
    # 35. placeholder matches implemented fields (title/company/jd_text/location;
    # skills surface through jd_text — proven by test_skill_term_in_description_matches)
    assert "Search jobs, companies, skills" in discover


# 22. existing callers unaffected (array shape + default cap preserved)
def test_existing_callers_compatible():
    client = _client()
    marker = f"pg-{uuid.uuid4().hex[:8]}"
    try:
        _seed(client, marker, 3)
        rows = client.get_all_jobs(limit=100)
        assert isinstance(rows, list) and len(rows) >= 3
    finally:
        _wipe(client, marker)
