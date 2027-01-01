"""
Phase 47 — Discover is a chronological library surface, not a ranked feed.

Contract:
- Discover renders the server page as-is (scraped_at DESC, id DESC).
- No client-side fit_score sorting, no "best" (>=70) universe filter, no
  frontend filtering that disagrees with filtered_total.
- Copy must not claim global "best matches" (that is the Opportunity Feed).
- Search/experience stay backend-side before pagination; hidden/dups stay
  excluded; scores remain visible as card metadata.

DB parts run on the isolated TEST database only (require_isolated_test_db
is fail-closed: unusable TEST DB skips, NEVER production).
"""
import json
import uuid
from pathlib import Path

import pytest

from tests.conftest import require_isolated_test_db

ROOT = Path(__file__).parent.parent
DISCOVER = (ROOT / "frontend" / "src" / "pages" / "discover-jobs.tsx").read_text()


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


def _seed(client, marker, n, fit=10, company="LibCo", hidden_at=None, dup_of=None):
    from datetime import datetime, timedelta
    base = datetime(2026, 6, 30, 0, 0, 0)
    urls = []
    for i in range(n):
        url = f"https://lib.io/{marker}/{i}"
        _exec(client,
              "INSERT INTO jobs (title, company, location, url, jd_text, source, scraped_at,"
              " match_details_json, canonical_id, is_duplicate_of, hidden_at, fit_score)"
              " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
              (f"Library Role {i}", f"{company} {marker}", "Remote", url, "Python role",
               "test", (base - timedelta(minutes=i)).isoformat(),
               json.dumps({"final_score": fit}), f"libcanon-{marker}-{i}", dup_of, hidden_at, fit))
        urls.append(url)
    return urls


def _wipe(client, marker):
    _exec(client, "DELETE FROM jobs WHERE url LIKE %s", (f"%{marker}%",))


# 1. no client-side fit_score sorting of the Discover job list
def test_no_client_fit_score_sort():
    assert "filteredByQuality" not in DISCOVER
    assert ".sort((a, b) =>" not in DISCOVER


# 2. no client-side "best" threshold removing jobs from a page
def test_no_client_best_threshold():
    assert 'useState<"best" | "all">' not in DISCOVER
    assert 'setFilter("best"' not in DISCOVER  # setFilter writes URL filters; there is no "best" filter
    assert "Best Matches" not in DISCOVER


# 3/11. copy does not claim global best matches; library wording present
def test_copy_is_library_truthful():
    assert "Best matches based on your profile" not in DISCOVER
    assert "Open jobs that match your roles, level and places" in DISCOVER
    for banned in ["top matches", "highest fit", "globally ranked"]:
        assert banned.lower() not in DISCOVER.lower()


# 4. server ordering is chronological and stable (scraped_at DESC, id DESC)
def test_server_order_chronological():
    client = _client()
    marker = f"ord-{uuid.uuid4().hex[:8]}"
    try:
        urls = _seed(client, marker, 3, fit=10)
        # Scope to this test's rows: applyr_test is shared, and 10 newer jobs from
        # any other test would push these 2026-06-30 seeds off an unscoped page 1.
        pg = client.get_jobs_page(q=marker, page=1, page_size=10)
        got = [j["url"] for j in pg["jobs"] if marker in j["url"]]
        assert got == urls, got  # newest-first seed order preserved
    finally:
        _wipe(client, marker)


# 5. low-fit-score job stays visible when it matches search/experience
def test_low_fit_job_visible_with_matching_search():
    client = _client()
    marker = f"low-{uuid.uuid4().hex[:8]}"
    try:
        _seed(client, marker, 2, fit=5)
        pg = client.get_jobs_page(q=marker, page=1, page_size=10)
        got = {j["url"] for j in pg["jobs"]}
        assert len(got) == 2, got
        assert all((j.get("fit_score") or 0) < 70 for j in pg["jobs"] if marker in (j.get("url") or ""))
    finally:
        _wipe(client, marker)


# 6. filtered_total equals the universe reachable through pagination
def test_filtered_total_matches_paginated_universe():
    client = _client()
    marker = f"uni-{uuid.uuid4().hex[:8]}"
    try:
        _seed(client, marker, 35, fit=20)
        p1 = client.get_jobs_page(q=marker, page=1, page_size=10)
        total = p1["filtered_total"]
        assert total == 35, total
        seen = set()
        pages = (total + 9) // 10
        for pg in range(1, pages + 1):
            for j in client.get_jobs_page(q=marker, page=pg, page_size=10)["jobs"]:
                seen.add(j["url"])
        assert len(seen) == total == 35
    finally:
        _wipe(client, marker)


# 7. search + experience filtering remain backend-side and correct
def test_search_experience_backend_correct():
    client = _client()
    marker = f"se-{uuid.uuid4().hex[:8]}"
    try:
        _seed(client, marker, 3, fit=30)
        _exec(client, "UPDATE jobs SET exp_min_years=3, exp_max_years=4 WHERE url LIKE %s", (f"%{marker}%",))
        assert client.get_jobs_page(q=marker, page=1, page_size=10)["filtered_total"] == 3
        assert client.get_jobs_page(q="ZZZ NOMATCH " + marker, page=1, page_size=10)["filtered_total"] == 0
        mid = client.get_jobs_page(q=marker, experience="intermediate", page=1, page_size=10)
        assert mid["filtered_total"] == 3, mid["filtered_total"]
        sen = client.get_jobs_page(q=marker, experience="senior", page=1, page_size=10)
        assert sen["filtered_total"] == 0, sen["filtered_total"]
    finally:
        _wipe(client, marker)


# 8/9. hidden jobs excluded, duplicate semantics unchanged
def test_hidden_duplicates_excluded():
    client = _client()
    marker = f"hd-{uuid.uuid4().hex[:8]}"
    try:
        urls = _seed(client, marker, 3, fit=40)
        _exec(client, "UPDATE jobs SET hidden_at=%s WHERE url=%s", ("2026-01-01T00:00:00", urls[0]))
        _exec(client, "UPDATE jobs SET is_duplicate_of=%s WHERE url=%s", ("999999", urls[1]))
        pg = client.get_jobs_page(q=marker, page=1, page_size=10)
        got = {j["url"] for j in pg["jobs"]}
        assert pg["filtered_total"] == 1, pg["filtered_total"]
        assert got == {urls[2]}, got
    finally:
        _wipe(client, marker)
