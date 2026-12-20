"""
Phase 40 — job hide/dismiss: soft canonical visibility, reversible.

- hidden_at TEXT NULL = visible; set = hidden (canonical family).
- Never deletes; applications/history/attribution untouched.
- Rediscovered observations of a hidden family stay hidden.
- Active surfaces exclude hidden; detail/history paths fetch by id.

DB parts run on the isolated TEST database only (require_isolated_test_db
is fail-closed: unusable TEST DB skips, NEVER production).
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


def _one(client, sql, args=None):
    conn = client._conn()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args) if args is not None else cur.execute(sql)
            return cur.fetchone()
    finally:
        client._put_conn(conn)


def _ensure_insert_columns(client):
    # insert_job needs production-shape columns; older TEST schemas may lack
    # some (e.g. needs_review). Add idempotently; mirrors _ensure_columns.
    conn = client._conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT column_name FROM information_schema.columns WHERE table_name='jobs'")
            existing = {r[0] for r in cur.fetchall()}
            for name, ddl in (("needs_review", "INTEGER DEFAULT 0"),
                              ("hidden_at", "TEXT"),
                              ("last_seen_at", "TEXT"),
                              ("source_url_canonical", "TEXT"),
                              ("source_reliability", "TEXT")):
                if name not in existing:
                    cur.execute(f"ALTER TABLE jobs ADD COLUMN {name} {ddl}")
        conn.commit()
    finally:
        client._put_conn(conn)


def _seed_family(client, marker, canon=None):
    """Canonical + one duplicate observation; returns (root_id, dup_id, canon)."""
    canon = canon or f"hide-{marker}"
    _exec(client,
          "INSERT INTO jobs (title, company, location, type, url, jd_text, canonical_id, source)"
          " VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
          ("Backend Engineer", f"HideCo {marker}", "Remote", "fulltime",
           f"https://hide.io/{marker}/root", "Python role", canon, "test"))
    root = _one(client, "SELECT id FROM jobs WHERE url=%s", (f"https://hide.io/{marker}/root",))[0]
    _exec(client,
          "INSERT INTO jobs (title, company, location, type, url, jd_text, canonical_id, source, is_duplicate_of)"
          " VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)",
          ("Backend Engineer", f"HideCo {marker}", "Remote", "fulltime",
           f"https://other.io/{marker}/obs", "Python role", canon, "test", str(root)))
    dup = _one(client, "SELECT id FROM jobs WHERE url=%s", (f"https://other.io/{marker}/obs",))[0]
    return root, dup, canon


def _wipe(client, marker):
    _exec(client, "DELETE FROM jobs WHERE url LIKE %s", (f"%{marker}%",))


# 1. migration/schema: hidden_at exists, nullable
def test_hidden_column_present_and_nullable():
    client = _client()
    conn = client._conn()
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT data_type, is_nullable FROM information_schema.columns WHERE table_name='jobs' AND column_name='hidden_at'")
            row = cur.fetchone()
        conn.commit()
    finally:
        client._put_conn(conn)
    assert row is not None, "migration 019 not applied to TEST DB"
    assert row[1] == "YES"


# 2. default visible
def test_new_jobs_visible_by_default():
    client = _client()
    marker = f"vis-{uuid.uuid4().hex[:8]}"
    try:
        root, dup, _ = _seed_family(client, marker)
        assert _one(client, "SELECT hidden_at FROM jobs WHERE id=%s", (root,))[0] is None
        assert _one(client, "SELECT hidden_at FROM jobs WHERE id=%s", (dup,))[0] is None
    finally:
        _wipe(client, marker)


# 3. hide canonical hides whole family
def test_hide_canonical_hides_family():
    client = _client()
    marker = f"fam-{uuid.uuid4().hex[:8]}"
    try:
        root, dup, _ = _seed_family(client, marker)
        res = client.set_job_hidden(root, True)
        assert res["found"] is True and res["hidden"] is True
        assert res["canonical_job_id"] == root
        assert res["affected"] == 2
        assert _one(client, "SELECT hidden_at FROM jobs WHERE id=%s", (root,))[0] is not None
        assert _one(client, "SELECT hidden_at FROM jobs WHERE id=%s", (dup,))[0] is not None
    finally:
        _wipe(client, marker)


# 3b. hide via duplicate id resolves to canonical root
def test_hide_duplicate_resolves_root():
    client = _client()
    marker = f"res-{uuid.uuid4().hex[:8]}"
    try:
        root, dup, _ = _seed_family(client, marker)
        res = client.set_job_hidden(dup, True)
        assert res["found"] is True and res["canonical_job_id"] == root
        assert _one(client, "SELECT hidden_at FROM jobs WHERE id=%s", (root,))[0] is not None
    finally:
        _wipe(client, marker)


# idempotent re-hide + unknown id
def test_hide_idempotent_and_unknown():
    client = _client()
    marker = f"idem-{uuid.uuid4().hex[:8]}"
    try:
        root, _, _ = _seed_family(client, marker)
        assert client.set_job_hidden(root, True)["affected"] == 2
        assert client.set_job_hidden(root, True)["affected"] == 0
        assert client.set_job_hidden(root, True)["found"] is True
        assert client.set_job_hidden(999999999, True)["found"] is False
    finally:
        _wipe(client, marker)


# 7. unhide restores family
def test_unhide_restores_family():
    client = _client()
    marker = f"unh-{uuid.uuid4().hex[:8]}"
    try:
        root, dup, _ = _seed_family(client, marker)
        client.set_job_hidden(root, True)
        res = client.set_job_hidden(root, False)
        assert res["hidden"] is False and res["affected"] == 2
        assert _one(client, "SELECT hidden_at FROM jobs WHERE id=%s", (root,))[0] is None
        assert _one(client, "SELECT hidden_at FROM jobs WHERE id=%s", (dup,))[0] is None
        assert client.set_job_hidden(root, False)["affected"] == 0
    finally:
        _wipe(client, marker)


# 5. exclusion from active listing; default includes (history-safe default)
def test_active_listing_excludes_hidden():
    client = _client()
    marker = f"lst-{uuid.uuid4().hex[:8]}"
    try:
        root, dup, _ = _seed_family(client, marker)
        assert len(client.get_all_jobs(limit=100, include_hidden=False)) >= 2
        client.set_job_hidden(root, True)
        urls = {j["url"] for j in client.get_all_jobs(limit=1000, include_hidden=False)}
        assert f"https://hide.io/{marker}/root" not in urls
        assert f"https://other.io/{marker}/obs" not in urls
        urls_all = {j["url"] for j in client.get_all_jobs(limit=1000)}
        assert f"https://hide.io/{marker}/root" in urls_all
    finally:
        _wipe(client, marker)


# rediscovery: same-URL re-seen never unhides; same-host new observation
# (same canonical_id) inherits hidden; cross-host separate canonicals stay
# visible by canonical_id design (documented model boundary).
def _computed_canon(title, company, location, url):
    from core.services.job_canonical_service import compute_canonical_id
    return compute_canonical_id(title, company, location, url)


def test_rediscovery_remains_hidden():
    client = _client()
    _ensure_insert_columns(client)
    marker = f"red-{uuid.uuid4().hex[:8]}"
    try:
        canon = _computed_canon("Backend Engineer", f"HideCo {marker}", "Remote",
                                f"https://hide.io/{marker}/root")
        root, _, _ = _seed_family(client, marker, canon=canon)
        client.set_job_hidden(root, True)
        # same-URL re-seen (insert_job touch path)
        client.insert_job({"title": "Backend Engineer", "company": f"HideCo {marker}",
                           "url": f"https://hide.io/{marker}/root", "source": "test",
                           "location": "Remote", "description_snippet": "Python role"})
        assert _one(client, "SELECT hidden_at FROM jobs WHERE id=%s", (root,))[0] is not None
        # new same-host observation of the hidden family inherits hidden
        client.insert_job({"title": "Backend Engineer", "company": f"HideCo {marker}",
                           "url": f"https://hide.io/{marker}/other", "source": "test",
                           "location": "Remote", "description_snippet": "Python role"})
        new_id = _one(client, "SELECT id FROM jobs WHERE url=%s", (f"https://hide.io/{marker}/other",))[0]
        assert _one(client, "SELECT hidden_at FROM jobs WHERE id=%s", (new_id,))[0] is not None
        # no duplicate deletion: all three rows present
        assert _one(client, "SELECT COUNT(*) FROM jobs WHERE url LIKE %s", (f"%{marker}%",))[0] == 3
        # and excluded from active listing
        urls = {j["url"] for j in client.get_all_jobs(limit=1000, include_hidden=False)}
        assert f"https://hide.io/{marker}/other" not in urls
    finally:
        _wipe(client, marker)


def test_cross_host_separate_canonical_stays_visible():
    # Model boundary (documented): cross-host observations hash to different
    # canonical_ids by design, so they form a separate (visible) family until
    # explicitly hidden. Never auto-hide across canonical boundaries.
    client = _client()
    _ensure_insert_columns(client)
    marker = f"xhost-{uuid.uuid4().hex[:8]}"
    try:
        root, _, _ = _seed_family(client, marker)
        client.set_job_hidden(root, True)
        client.insert_job({"title": "Backend Engineer", "company": f"HideCo {marker}",
                           "url": f"https://third.io/{marker}/new", "source": "test",
                           "location": "Remote", "description_snippet": "Python role"})
        row = _one(client, "SELECT id, hidden_at, canonical_id FROM jobs WHERE url=%s",
                   (f"https://third.io/{marker}/new",))
        assert row is not None
        assert row[1] is None
    finally:
        _wipe(client, marker)


# frontend hide affordances present (file-content contract, Phase 26 convention)
def test_frontend_hide_action_present():
    from pathlib import Path
    repo = Path(__file__).parent.parent
    discover = (repo / "frontend" / "src" / "pages" / "discover-jobs.tsx").read_text(encoding="utf-8", errors="ignore")
    assert "Hide job" in discover
    assert "hideMut" in discover or "useHideJob" in discover
    detail = (repo / "frontend" / "src" / "pages" / "job-detail.tsx").read_text(encoding="utf-8", errors="ignore")
    assert "Hide job" in detail
    assert "Restore to discovery" in detail
    api = (repo / "frontend" / "src" / "api" / "jobs.ts").read_text(encoding="utf-8", errors="ignore")
    assert "/hide" in api and "/unhide" in api
    # never labeled delete (soft hide, not a database deletion)
    assert "Delete job" not in discover and "Delete job" not in detail


# 6/12. detail path unaffected (fetch by id returns hidden job)
def test_detail_path_returns_hidden_job():
    client = _client()
    marker = f"det-{uuid.uuid4().hex[:8]}"
    try:
        root, _, _ = _seed_family(client, marker)
        client.set_job_hidden(root, True)
        job = client.get_job_by_id(root)
        assert job is not None and job["hidden_at"] is not None
    finally:
        _wipe(client, marker)


# 8. application history safety across states
def test_application_history_safe():
    from core.services.application_service import ApplicationService
    from core.services.interview_store_service import InterviewStoreService
    from core.services.follow_up_service import FollowUpService
    client = _client()
    _ = client  # guard routes shared pool at TEST
    marker = f"app-{uuid.uuid4().hex[:8]}"
    try:
        root, _, _ = _seed_family(client, marker)
        svc = ApplicationService()
        # 1. no application yet -> hide works
        assert client.set_job_hidden(root, True)["found"] is True
        client.set_job_hidden(root, False)
        # 2/3. PREPARING then READY_TO_APPLY via direct state update (fixture-level)
        app = svc.create_application(job_id=root)
        assert app["current_state"] == "PREPARING"
        assert client.set_job_hidden(root, True)["found"] is True
        _exec(client, "UPDATE applications SET current_state='READY_TO_APPLY' WHERE id=%s", (app["id"],))
        assert client.set_job_hidden(root, True)["found"] is True
        # 4. APPLIED via legal transition
        svc.apply_application(app["id"])
        assert client.set_job_hidden(root, True)["found"] is True
        # 5. interview + follow-up + outcome history
        iv = InterviewStoreService().create(app["id"], stage="TECHNICAL")
        fu = FollowUpService().create(application_id=app["id"])
        svc.set_outcome(app["id"], "REJECTED")
        assert client.set_job_hidden(root, True)["found"] is True
        # history intact, states unaltered by hide
        assert _one(client, "SELECT current_state FROM applications WHERE id=%s", (app["id"],))[0] == "CLOSED"
        assert _one(client, "SELECT COUNT(*) FROM interviews WHERE application_id=%s", (app["id"],))[0] == 1
        assert _one(client, "SELECT COUNT(*) FROM follow_ups WHERE application_id=%s", (app["id"],))[0] >= 1
        assert _one(client, "SELECT COUNT(*) FROM application_outcomes WHERE application_id=%s", (app["id"],))[0] == 1
        # 6. historical linkage resolves through hidden job
        assert _one(client, "SELECT job_id FROM applications WHERE id=%s", (app["id"],))[0] == root
        assert client.get_job_by_id(root)["id"] == root
        # 7/8. unhide restores visibility without touching application state
        client.set_job_hidden(root, False)
        assert _one(client, "SELECT current_state FROM applications WHERE id=%s", (app["id"],))[0] == "CLOSED"
        assert _one(client, "SELECT hidden_at FROM jobs WHERE id=%s", (root,))[0] is None
    finally:
        _exec(client, "DELETE FROM follow_ups WHERE application_id IN (SELECT id FROM applications WHERE job_id IN (SELECT id FROM jobs WHERE url LIKE %s))", (f"%{marker}%",))
        _exec(client, "DELETE FROM interviews WHERE application_id IN (SELECT id FROM applications WHERE job_id IN (SELECT id FROM jobs WHERE url LIKE %s))", (f"%{marker}%",))
        _exec(client, "DELETE FROM application_outcomes WHERE application_id IN (SELECT id FROM applications WHERE job_id IN (SELECT id FROM jobs WHERE url LIKE %s))", (f"%{marker}%",))
        _exec(client, "DELETE FROM applications WHERE job_id IN (SELECT id FROM jobs WHERE url LIKE %s)", (f"%{marker}%",))
        _wipe(client, marker)


# endpoint contract: hide/unhide/404, idempotent, via real set_job_hidden
def test_hide_endpoints(monkeypatch):
    import ui.app as appmod
    client = _client()
    _ensure_insert_columns(client)
    monkeypatch.setattr(appmod, "get_db", lambda: client)
    appmod.app.config["TESTING"] = True
    tc = appmod.app.test_client()
    marker = f"ep-{uuid.uuid4().hex[:8]}"
    try:
        root, dup, _ = _seed_family(client, marker)
        r = tc.post(f"/api/jobs/{root}/hide")
        assert r.status_code == 200
        body = r.get_json()
        assert body["success"] is True and body["hidden"] is True
        assert body["canonical_job_id"] == root
        assert _one(client, "SELECT hidden_at FROM jobs WHERE id=%s", (dup,))[0] is not None
        # idempotent re-hide
        r2 = tc.post(f"/api/jobs/{root}/hide")
        assert r2.status_code == 200 and r2.get_json()["success"] is True
        # unhide restores
        r3 = tc.post(f"/api/jobs/{dup}/unhide")
        assert r3.status_code == 200 and r3.get_json()["hidden"] is False
        assert _one(client, "SELECT hidden_at FROM jobs WHERE id=%s", (root,))[0] is None
        # unknown job -> 404, no creation
        r4 = tc.post("/api/jobs/999999999/hide")
        assert r4.status_code == 404
        assert r4.get_json()["success"] is False
    finally:
        _wipe(client, marker)


# canonical resolver still works on hidden families
def test_canonical_resolve_on_hidden():
    from core.services.job_canonical_service import resolve_canonical_target
    client = _client()
    marker = f"cn-{uuid.uuid4().hex[:8]}"
    try:
        root, dup, canon = _seed_family(client, marker)
        client.set_job_hidden(root, True)
        conn = client._conn()
        try:
            assert resolve_canonical_target(conn, canon, dup) == root
        finally:
            client._put_conn(conn)
    finally:
        _wipe(client, marker)
