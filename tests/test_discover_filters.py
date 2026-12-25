"""
Phase 42 — Discover search + experience filters: honest backend filtering.

- q/experience filter in SQL BEFORE the 100-row cap; hidden excluded.
- experience bands from the existing parser chain (never fabricated):
  NULL = not specified (never 0/fresher).
- Frontend contract markers (single search input, debounce, bands, labels).

DB parts run on the isolated TEST database only (require_isolated_test_db
is fail-closed: unusable TEST DB skips, NEVER production).
"""
import uuid

import pytest

from tests.conftest import require_isolated_test_db
from core.services.experience_bands import (
    band_for_min, normalize_band, experience_where, parse_min_max, BANDS)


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


def _one(client, sql, args=None):
    conn = client._conn()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args) if args is not None else cur.execute(sql)
            return cur.fetchone()
    finally:
        client._put_conn(conn)


def _seed(client, marker, **kw):
    row = {"title": "Engineer", "company": "Acme", "location": "Remote",
           "url": f"https://cap.io/{marker}/{uuid.uuid4().hex[:6]}",
           "jd_text": "Python role", "source": "test"}
    row.update(kw)
    _exec(client,
          "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at, exp_min_years, exp_max_years, hidden_at)"
          " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
          (row["title"], row["company"], row["location"], row["url"], row["jd_text"], row["source"],
           "2026-01-01T00:00:00+00:00", kw.get("exp_min_years"), kw.get("exp_max_years"), kw.get("hidden_at")))
    return row["url"]


def _wipe(client, marker):
    _exec(client, "DELETE FROM jobs WHERE url LIKE %s", (f"%{marker}%",))


# 1. experience columns exist (nullable REAL)
def test_experience_columns_present():
    client = _client()
    conn = client._conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT column_name, data_type, is_nullable FROM information_schema.columns WHERE table_name='jobs' AND column_name IN ('exp_min_years','exp_max_years')")
            got = {r[0]: (r[1], r[2]) for r in cur.fetchall()}
        conn.commit()
    finally:
        client._put_conn(conn)
    assert got["exp_min_years"][0] in ("real", "double precision", "numeric")
    assert got["exp_min_years"][1] == "YES"
    assert got["exp_max_years"][1] == "YES"


# 2. existing jobs default safely (NULL)
def test_existing_default_null():
    client = _client()
    marker = f"def-{uuid.uuid4().hex[:8]}"
    try:
        url = _seed(client, marker)
        row = _one(client, "SELECT exp_min_years, exp_max_years FROM jobs WHERE url=%s", (url,))
        assert row[0] is None and row[1] is None
    finally:
        _wipe(client, marker)


# 3-7. deterministic parsing via existing chain
def test_parse_minimum():
    assert parse_min_max("Need 2 years experience with Python") == (2.0, None)


def test_parse_range():
    assert parse_min_max("Requires 3-5 years of backend work") == (3.0, 5.0)


def test_parse_open_ended():
    assert parse_min_max("2+ years of experience required") == (2.0, None)


def test_parse_unknown_none():
    assert parse_min_max("Great role, apply now, remote friendly") == (None, None)
    assert parse_min_max("") == (None, None)
    assert parse_min_max(None) == (None, None)


# 8. unknown is not zero / not fresher
def test_unknown_not_zero():
    assert band_for_min(None) == "unspecified"
    assert normalize_band("") == "all"
    assert normalize_band("bogus-band") == "all"


# 9-11. band mapping incl. boundaries
def test_band_mapping():
    assert band_for_min(0) == "fresher"
    assert band_for_min(1) == "fresher"
    assert band_for_min(1.5) == "intermediate"
    assert band_for_min(2) == "intermediate"
    assert band_for_min(4) == "intermediate"
    assert band_for_min(5) == "senior"
    assert band_for_min(28) == "senior"
    assert BANDS["fresher"]["min_hi"] == 1 and BANDS["intermediate"]["min_lo"] == 2
    assert BANDS["senior"]["min_lo"] == 5


# 12-14. q search: field match, case-insensitive, empty/whitespace = no filter
def test_search_matches_fields_case_insensitive():
    client = _client()
    marker = f"q-{uuid.uuid4().hex[:8]}"
    try:
        _seed(client, marker, title="Quantum Ferret Wrangler", company="Acme")
        _seed(client, marker, title="Other", company="ZebraTango")
        got = client.get_all_jobs(limit=100, include_hidden=False, q="ferret")
        assert any("Ferret" in (j["title"] or "") for j in got)
        got2 = client.get_all_jobs(limit=100, include_hidden=False, q="ZEBRATANGO")
        assert any("ZebraTango" in (j["company"] or "") for j in got2)
        # A whitespace-only q is no filter at all, the same as an empty q. Checked on the
        # shared WHERE builder: two whole-table reads can differ when another test
        # writes to the shared applyr_test database in between.
        from db.db_client import DBClient
        blank = DBClient._active_jobs_where("", None, False)
        assert DBClient._active_jobs_where("   ", None, False) == blank
        assert blank[1] == []
        spaced = client.get_all_jobs(limit=100, include_hidden=False, q="  ferret  ")
        assert any("Ferret" in (j["title"] or "") for j in spaced)
    finally:
        _wipe(client, marker)


# 15. search BEFORE cap: newest non-matching rows must not displace matches.
# A cap-first implementation would return the 50 newest (non-matching) rows;
# filter-first returns only matches.
def test_search_before_cap():
    client = _client()
    marker = f"cap-{uuid.uuid4().hex[:8]}"
    try:
        for i in range(50):
            _exec(client, "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                  (f"ZZZ Qwerty {i}", "Acme", "Remote", f"https://cap.io/{marker}/noise-{i}", "x", "test", "2026-07-01T00:00:00"))
        for i in range(60):
            _exec(client, "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                  (f"CapMarker Role {i}", "Acme", "Remote", f"https://cap.io/{marker}/mid-{i}", "x", "test", "2026-06-01T00:00:00"))
        for i in range(5):
            _exec(client, "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                  (f"CapMarker Old {i}", "Acme", "Remote", f"https://cap.io/{marker}/old-{i}", "x", "test", f"2020-01-01T00:00:0{i}"))
        got = client.get_all_jobs(limit=100, include_hidden=False, q="CapMarker")
        assert len(got) == 65
        assert all("CapMarker" in (j["title"] or "") for j in got)
        assert not any("Qwerty" in (j["title"] or "") for j in got)
        assert client.count_jobs_filtered(q="CapMarker") == 65
    finally:
        _wipe(client, marker)


# 16. experience BEFORE cap (same intruder technique with exp values)
def test_experience_before_cap():
    client = _client()
    marker = f"exp-{uuid.uuid4().hex[:8]}"
    try:
        for i in range(50):
            _exec(client, "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at, exp_min_years) VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                  (f"Senior Noise {i}", "Acme", "Remote", f"https://cap.io/{marker}/noise-{i}", "9 years exp", "test", "2026-07-01T00:00:00", 9.0))
        for i in range(60):
            _exec(client, "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at, exp_min_years, exp_max_years) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                  (f"Mid Role {i}", "Acme", "Remote", f"https://cap.io/{marker}/mid-{i}", "3 years exp", "test", "2026-06-01T00:00:00", 3.0, None))
        for i in range(5):
            _exec(client, "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at, exp_min_years, exp_max_years) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                  (f"Mid Old {i}", "Acme", "Remote", f"https://cap.io/{marker}/old-{i}", "4 years exp", "test", f"2020-01-01T00:00:0{i}", 4.0, None))
        for i in range(3):
            _exec(client, "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at) VALUES (%s,%s,%s,%s,%s,%s,%s)",
                  (f"Unspecified {i}", "Acme", "Remote", f"https://cap.io/{marker}/uns-{i}", "x", "test", "2026-06-01T00:00:00"))
        got = client.get_all_jobs(limit=100, include_hidden=False, experience="intermediate")
        assert len(got) == 65
        for j in got:
            assert j["exp_min_years"] is not None and 2 <= j["exp_min_years"] <= 4
        assert not any("Noise" in (j["title"] or "") for j in got)
        assert client.count_jobs_filtered(experience="intermediate") >= 65
        uns = client.count_jobs_filtered(experience="unspecified")
        assert uns >= 3
        assert f"https://cap.io/{marker}/uns-0" in {j["url"] for j in client.get_all_jobs(limit=1000, include_hidden=False, experience="unspecified")}
    finally:
        _wipe(client, marker)


# 17/18. hidden excluded from search + experience results
def test_hidden_excluded_from_search_and_experience():
    client = _client()
    marker = f"hid-{uuid.uuid4().hex[:8]}"
    try:
        url = _seed(client, marker, title="Hidden Ferret", exp_min_years=3.0)
        jid = _one(client, "SELECT id FROM jobs WHERE url=%s", (url,))[0]
        client.set_job_hidden(jid, True)
        assert all("Ferret" not in (j["title"] or "") or marker not in (j["url"] or "")
                   for j in client.get_all_jobs(limit=1000, include_hidden=False, q="ferret"))
        assert url not in {j["url"] for j in client.get_all_jobs(limit=1000, include_hidden=False, experience="intermediate")}
        assert client.count_jobs_filtered(q="ferret") == len(
            [j for j in client.get_all_jobs(limit=1000, include_hidden=False, q="ferret")])
    finally:
        _wipe(client, marker)


# 19. duplicates obey existing semantics (still returned; frontend strips)
def test_duplicates_unchanged_in_listing():
    client = _client()
    marker = f"dup-{uuid.uuid4().hex[:8]}"
    try:
        _exec(client, "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at, canonical_id, is_duplicate_of) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
              ("T", "C", "R", f"https://cap.io/{marker}/a", "x", "test", "2026-01-01T00:00:00", f"canon-{marker}", None))
        _exec(client, "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at, canonical_id, is_duplicate_of) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
              ("T", "C", "R", f"https://cap.io/{marker}/b", "x", "test", "2026-01-01T00:00:00", f"canon-{marker}", "1"))
        urls = {j["url"] for j in client.get_all_jobs(limit=1000, include_hidden=False)}
        assert f"https://cap.io/{marker}/a" in urls and f"https://cap.io/{marker}/b" in urls
    finally:
        _wipe(client, marker)


# 20. rediscovery does not erase experience metadata
def test_rediscovery_preserves_experience():
    client = _client()
    marker = f"reexp-{uuid.uuid4().hex[:8]}"
    try:
        url = f"https://cap.io/{marker}/job"
        _exec(client, "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at, exp_min_years, exp_max_years) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
              ("T", "C", "R", url, "3 years exp", "test", "2026-01-01T00:00:00", 3.0, None))
        client.insert_job({"title": "T", "company": "C", "url": url, "source": "test",
                           "location": "R", "description_snippet": "changed text without years"})
        row = _one(client, "SELECT exp_min_years, exp_max_years, last_seen_at FROM jobs WHERE url=%s", (url,))
        assert (row[0], row[1]) == (3.0, None)
    finally:
        _wipe(client, marker)


# 21. migration idempotence
def test_migration_idempotent():
    from pathlib import Path
    sql = (Path(__file__).parent.parent / "db" / "migrations" / "021_job_experience.sql").read_text()
    client = _client()
    conn = client._conn()
    try:
        with conn.cursor() as cur:
            cur.execute(sql)
            cur.execute(sql)
        conn.commit()
        with conn.cursor() as cur:
            cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name='jobs' AND column_name IN ('exp_min_years','exp_max_years')")
            assert sorted(r[0] for r in cur.fetchall()) == ["exp_max_years", "exp_min_years"]
        conn.commit()
    finally:
        client._put_conn(conn)


# 22-31. frontend contract markers
def test_frontend_search_and_filter_contract():
    from pathlib import Path
    repo = Path(__file__).parent.parent
    discover = (repo / "frontend" / "src" / "pages" / "discover-jobs.tsx").read_text(encoding="utf-8", errors="ignore")
    # 22/23/24. single search input, backend wiring, debounce
    assert discover.count("Search jobs, companies, skills") >= 1
    assert "useDiscoverJobs" in discover and "fetchJobsMeta" in (repo / "frontend" / "src" / "hooks" / "use-jobs.ts").read_text(encoding="utf-8", errors="ignore")
    assert "setTimeout" in discover and "clearTimeout" in discover and "400" in discover
    # 25/26/27. bands incl. distinct Not specified
    for label in ("Any experience", "Entry (0–1 yrs)", "Mid (2–4 yrs)", "Senior (5+ yrs)", "Not specified"):
        assert label in discover, label
    # 28. combine + reset
    assert "setSearchParams" in discover and "resetSearch" in discover and "Clear filters" in discover
    assert "filtered_total" in discover or "filteredTotal" in discover
    # 29. exactly one job-search input on Discover
    assert discover.count('aria-label="Search jobs, companies, skills"') == 1
    # 30. topbar command palette intact
    topbar = (repo / "frontend" / "src" / "components" / "layout" / "topbar.tsx").read_text(encoding="utf-8", errors="ignore")
    assert "⌘K" in topbar and "setCommandOpen" in topbar
    # 31. Applications is now the board (PRD phase 3); the job list keeps its search
    board = (repo / "frontend" / "src" / "components" / "applications" / "applications-board.tsx").read_text(encoding="utf-8", errors="ignore")
    assert "Move to" in board
