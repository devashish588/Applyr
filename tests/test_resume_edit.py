"""
Phase 41 — resume structured editing: write contract, validation, version
concurrency, derived fields, history safety, export consumption.

DB parts run on the isolated TEST database only (TEST_DATABASE_URL derived
like test_master_resume.py; fail-closed via require_isolated_test_db where
a client is needed). NEVER production.
"""
import json
import os
import uuid
from pathlib import Path

import psycopg2
import pytest


def _test_url():
    url = os.getenv("TEST_DATABASE_URL", "")
    if url:
        return url
    from dotenv import load_dotenv
    load_dotenv(Path(__file__).parent.parent / ".env", override=True)
    prod = os.getenv("DATABASE_URL", "")
    if "/neondb?" in prod:
        return prod.replace("/neondb?", "/applyr_test?")
    return prod.replace("/neondb", "/applyr_test")


def _ensure_schema(conn):
    cur = conn.cursor()
    try:
        cur.execute(Path("db/migrations/011_master_resume.sql").read_text())
        cur.execute(Path("db/migrations/020_resume_editing.sql").read_text())
        cur.execute("""
            CREATE TABLE IF NOT EXISTS resume_data (
                id SERIAL PRIMARY KEY, filename TEXT, file_size INTEGER, uploaded_at TEXT,
                parsed_at TEXT, parse_status TEXT DEFAULT 'pending',
                parsed_json TEXT, skills_json TEXT, roles_json TEXT, health_json TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS jobs (
                id SERIAL PRIMARY KEY, title TEXT, company TEXT, url TEXT UNIQUE,
                source TEXT, location TEXT, jd_text TEXT, fit_score INTEGER, status TEXT DEFAULT 'found',
                scraped_at TEXT, last_seen_at TEXT, canonical_id TEXT, source_url_canonical TEXT,
                source_reliability TEXT, is_duplicate_of TEXT, match_details_json TEXT
            )
        """)
        cur.execute("""
            CREATE TABLE IF NOT EXISTS applications (
                id SERIAL PRIMARY KEY, job_id INTEGER, attempt_number INTEGER NOT NULL,
                previous_application_id INTEGER, candidate_id TEXT DEFAULT 'primary_candidate',
                job_title_snapshot TEXT, company_snapshot TEXT,
                current_state TEXT NOT NULL, last_state_change_at TEXT, created_at TEXT, submitted_at TEXT,
                resume_path TEXT, cover_letter_path TEXT, match_snapshot TEXT, priority_snapshot TEXT,
                resume_id INTEGER
            )
        """)
        conn.commit()
    finally:
        cur.close()


def _base_parsed():
    return {
        "name": "Test User", "email": "t@example.com", "phone": "123",
        "linkedin": None, "github": None, "portfolio": None,
        "skills": ["Python", "SQL"],
        "experience": [{"company": "Acme", "role": "Engineer", "title": "Engineer",
                        "start_date": "2022", "end_date": "Present",
                        "description": "Built X\nShipped Y",
                        "technologies_used": ["Python"]}],
        "projects": [{"name": "P1", "description": "Did things",
                      "tech_stack": ["Python"], "technologies": ["Python"],
                      "github": "", "deployment": ""}],
        "education": [{"institution": "Uni", "degree": "BS", "field": "CS",
                       "cgpa": "", "start_year": "2018", "end_year": "2022"}],
        "certifications": ["AWS"],
        "roles": ["Engineer"],
        "evidence": {"note": "kept"},
        "quality_score": 9.5,
    }


def _seed_active(conn, parsed=None):
    from tests.conftest import require_isolated_test_db  # noqa - ensures TEST pool routing
    require_isolated_test_db()
    parsed = parsed if parsed is not None else _base_parsed()
    with conn.cursor() as cur:
        cur.execute(
            """INSERT INTO resumes (filename, stored_path, file_size, mime_type, status, active,
                                    uploaded_at, parsed_at, parsed_json, skills_json, roles_json,
                                    health_json, version)
               VALUES (%s,%s,%s,%s,%s,TRUE,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
            ("test.pdf", "/tmp/test.pdf", 10, "application/pdf", "READY",
             "2026-01-01T00:00:00+00:00", "2026-01-01T00:00:00+00:00",
             json.dumps(parsed), json.dumps(parsed.get("skills", [])),
             json.dumps(parsed.get("roles", [])), json.dumps({"resume_parsed": True}), 1),
        )
        rid = cur.fetchone()[0]
    conn.commit()
    return rid


@pytest.fixture(scope="module")
def mod_conn():
    c = psycopg2.connect(_test_url())
    _ensure_schema(c)
    yield c
    c.close()


@pytest.fixture(autouse=True)
def clean(mod_conn):
    with mod_conn.cursor() as cur:
        for t in ("applications", "resumes", "resume_data", "jobs"):
            try:
                cur.execute(f"DELETE FROM {t}")
            except Exception:
                pass
    mod_conn.commit()
    yield
    with mod_conn.cursor() as cur:
        for t in ("applications", "resumes", "resume_data", "jobs"):
            try:
                cur.execute(f"DELETE FROM {t}")
            except Exception:
                pass
    mod_conn.commit()


def _svc():
    from core.services.master_resume_service import get_master_resume_service
    return get_master_resume_service()


# 1. GET existing structured resume
def test_get_active_structured(mod_conn):
    _seed_active(mod_conn)
    rec = _svc().get_active()
    assert rec and rec["active"] is True
    assert rec["parsed_json"]["name"] == "Test User"
    assert rec["version"] == 1


# 2/5/6/11. valid structured update (edit experience/contact/skills)
def test_valid_update_edits_sections(mod_conn):
    _seed_active(mod_conn)
    p = _base_parsed()
    p["name"] = "Renamed User"
    p["skills"] = ["Python", "SQL", "Go"]
    p["experience"][0]["role"] = "Senior Engineer"
    out = _svc().update_structured(p, 1)
    assert out["version"] == 2
    assert out["updated_at"] is not None
    assert out["parsed_json"]["name"] == "Renamed User"
    assert out["parsed_json"]["experience"][0]["role"] == "Senior Engineer"
    assert out["skills_json"] == ["Python", "SQL", "Go"]
    assert out["roles_json"] == ["Engineer"]
    assert out["health_json"] == {"resume_parsed": True}


# 3/4. malformed + invalid types rejected
def test_malformed_rejected(mod_conn):
    _seed_active(mod_conn)
    with pytest.raises(ValueError):
        _svc().update_structured(["not", "a", "dict"], 1)
    with pytest.raises(ValueError):
        _svc().update_structured({}, 1)
    with pytest.raises(ValueError):
        _svc().update_structured(_base_parsed(), "1")
    with pytest.raises(ValueError):
        _svc().update_structured({**_base_parsed(), "skills": "Python"}, 1)
    with pytest.raises(ValueError):
        _svc().update_structured({**_base_parsed(), "experience": ["nope"]}, 1)
    with pytest.raises(ValueError):
        _svc().update_structured({**_base_parsed(), "education": "Uni"}, 1)


# 5/6. add + edit experience
def test_add_edit_experience(mod_conn):
    _seed_active(mod_conn)
    p = _base_parsed()
    p["experience"].append({"company": "Beta", "role": "Lead", "title": "Lead",
                            "start_date": "2024", "end_date": "", "description": "Led Z",
                            "technologies_used": ["Go"]})
    out = _svc().update_structured(p, 1)
    assert len(out["parsed_json"]["experience"]) == 2
    p2 = dict(out["parsed_json"])
    p2["experience"][1]["role"] = "Staff"
    out2 = _svc().update_structured(p2, 2)
    assert out2["parsed_json"]["experience"][1]["role"] == "Staff"
    assert out2["version"] == 3


# 7/8. add + remove bullets (description lines)
def test_add_remove_bullets(mod_conn):
    _seed_active(mod_conn)
    p = _base_parsed()
    p["experience"][0]["description"] = "Built X\nShipped Y\nLed Z"
    out = _svc().update_structured(p, 1)
    assert out["parsed_json"]["experience"][0]["description"].splitlines() == ["Built X", "Shipped Y", "Led Z"]
    p2 = dict(out["parsed_json"])
    p2["experience"][0]["description"] = "Built X"
    out2 = _svc().update_structured(p2, 2)
    assert out2["parsed_json"]["experience"][0]["description"] == "Built X"


# 9/10. add + remove project
def test_add_remove_project(mod_conn):
    _seed_active(mod_conn)
    p = _base_parsed()
    p["projects"].append({"name": "P2", "description": "More", "tech_stack": [],
                          "technologies": [], "github": "", "deployment": ""})
    out = _svc().update_structured(p, 1)
    assert len(out["parsed_json"]["projects"]) == 2
    p2 = dict(out["parsed_json"])
    p2["projects"] = [pr for pr in p2["projects"] if pr["name"] != "P1"]
    out2 = _svc().update_structured(p2, 2)
    assert [pr["name"] for pr in out2["parsed_json"]["projects"]] == ["P2"]


# unknown keys pass through; active stays active
def test_unknown_keys_preserved_and_active(mod_conn):
    _seed_active(mod_conn)
    p = _base_parsed()
    p["name"] = "Keeps Unknowns"
    out = _svc().update_structured(p, 1)
    assert out["parsed_json"]["evidence"] == {"note": "kept"}
    assert out["parsed_json"]["quality_score"] == 9.5
    rec = _svc().get_active()
    assert rec["active"] is True


# 12. idempotence: same content, fresh versions -> same state
def test_save_idempotence(mod_conn):
    _seed_active(mod_conn)
    p = _base_parsed()
    p["name"] = "Same"
    out1 = _svc().update_structured(p, 1)
    out2 = _svc().update_structured(dict(out1["parsed_json"]), 2)
    assert out2["parsed_json"] == out1["parsed_json"]
    assert out2["version"] == 3


# 13. optimistic concurrency: stale rejected, fresh accepted
def test_version_conflict(mod_conn):
    _seed_active(mod_conn)
    p = _base_parsed()
    p["name"] = "V2"
    _svc().update_structured(p, 1)
    with pytest.raises(ValueError, match="version_conflict"):
        _svc().update_structured({**_base_parsed(), "name": "stale"}, 1)
    out = _svc().update_structured({**_base_parsed(), "name": "V3"}, 2)
    assert out["version"] == 3 and out["parsed_json"]["name"] == "V3"


# 15/16. history safe; failed save leaves state intact
def test_history_safe_and_failed_save_clean(mod_conn):
    _seed_active(mod_conn)
    with mod_conn.cursor() as cur:
        cur.execute("INSERT INTO jobs (title, company, url, source, location, jd_text, scraped_at) VALUES (%s,%s,%s,%s,%s,%s,%s) RETURNING id",
                    ("J", "C", f"https://example.com/h-{uuid.uuid4().hex[:6]}", "test", "R", "x", "2026-01-01T00:00:00+00:00"))
        jid = cur.fetchone()[0]
    mod_conn.commit()
    from core.services.application_service import ApplicationService
    app = ApplicationService().create_application(job_id=jid)
    before = dict(app)
    _svc().update_structured({**_base_parsed(), "name": "Edited"}, 1)
    after = ApplicationService().get_application(app["id"])
    for k in ("current_state", "job_id", "resume_id", "created_at"):
        assert after.get(k) == before.get(k), k
    snap_before = _svc().get_active()["parsed_json"]
    with pytest.raises(ValueError):
        _svc().update_structured("broken", 2)
    assert _svc().get_active()["parsed_json"] == snap_before


# frontend editor contract (file-content assertions, repo convention):
# sections, add/remove controls, dirty/save/cancel, correct endpoint, guards
def test_frontend_editor_contract():
    studio = (Path(__file__).parent.parent / "frontend" / "src" / "pages" / "resume-studio.tsx").read_text(encoding="utf-8", errors="ignore")
    for marker in ("Edit Resume Content", "useSaveResume", "Unsaved changes", "Discard",
                   "Save changes", "Saving…", "+ Add Experience", "+ Add Project", "+ Add Education",
                   "Remove experience", "Remove project", "Remove education",
                   "Bullets (one per line)", "isPending"):
        assert marker in studio, marker
    api = (Path(__file__).parent.parent / "frontend" / "src" / "api" / "resume.ts").read_text(encoding="utf-8", errors="ignore")
    assert "client.put" in api and "/api/resume/parsed" in api
    hooks = (Path(__file__).parent.parent / "frontend" / "src" / "hooks" / "use-resume.ts").read_text(encoding="utf-8", errors="ignore")
    assert "useSaveResume" in hooks
    assert "parsedResume" in hooks  # save invalidates authoritative queries


# legacy mirror + derived getters reflect edits (export/consumption path)
def test_legacy_mirror_and_getters_reflect_edit(mod_conn):
    _seed_active(mod_conn)
    p = _base_parsed()
    p["skills"] = ["Python", "Rust"]
    _svc().update_structured(p, 1)
    with mod_conn.cursor() as cur:
        cur.execute("SELECT parsed_json, skills_json FROM resume_data ORDER BY id DESC LIMIT 1")
        row = cur.fetchone()
    assert row is not None, "legacy mirror missing"
    import json as _json
    assert "Rust" in (_json.loads(row[1]) if isinstance(row[1], str) else row[1])
    rec = _svc().get_active()
    assert "Rust" in rec["skills_json"]
