"""
Master Resume Service — single active resume with history preservation.
Active resume is authoritative for Candidate Intelligence / Studio new runs.
Historical applications retain their own tailored artifacts and snapshots.
No runtime DDL: tables come from db/migrations/011_master_resume.sql.
"""
from __future__ import annotations
import functools
import os
import uuid
import json
import logging
import mimetypes
import shutil
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional, Dict, Any, List

from psycopg2.extras import RealDictCursor

logger = logging.getLogger(__name__)

ALLOWED_EXTS = {"pdf", "docx", "doc", "txt"}
MAX_SIZE = 10 * 1024 * 1024  # 10MB
NOT_A_RESUME = "That doesn't look like a resume: it has no contact details, education, work or projects."
UNREADABLE = ("Couldn't read any text in that file. If it is a scan or a photo, use the original PDF or Word file.")


def why_refused(rec: dict) -> str:
    """What to tell the person about a file that was not taken."""
    return NOT_A_RESUME if rec.get("parse_error") == NOT_A_RESUME else UNREADABLE
ROOT = Path(__file__).parent.parent.parent
RESUME_DIR = ROOT / "resume"


def _resume_dir() -> Path:
    # Test isolation: MASTER_RESUME_DIR overrides production resume/ dir.
    # Production default remains resume/<uuid>_<safe>. No behavior change unless env set.
    override = os.getenv("MASTER_RESUME_DIR", "").strip()
    if override:
        p = Path(override)
        if not p.is_absolute():
            p = (ROOT / p).resolve()
        return p
    return RESUME_DIR


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _safe_filename(name: str) -> str:
    base = os.path.basename(name or "")
    safe = "".join(c if c.isalnum() or c in "._- " else "_" for c in base).strip()
    if not safe:
        safe = "resume.pdf"
    safe = safe.replace("..", "_")
    return safe[:120]


def _ext(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def _resolve_db_url() -> str:
    from core.services.application_service import _resolve_database_url
    return _resolve_database_url()


def _conn(autocommit: bool = False):
    """A pooled connection (db.pg_pool); close() returns it to the pool."""
    from db import pg_pool
    url = _resolve_db_url()
    if not url:
        raise RuntimeError("DATABASE_URL not set (run migration 011_master_resume.sql)")
    return pg_pool.connect(url, autocommit=autocommit)


_RESUMES_TABLE_SEEN: set = set()  # DSNs where the table was found; it is never dropped


def _has_resumes_table(conn) -> bool:
    dsn = getattr(conn, "dsn", None)
    if isinstance(dsn, str) and dsn in _RESUMES_TABLE_SEEN:
        return True  # skip a ~250 ms round trip on every get_active
    try:
        with conn.cursor() as cur:
            cur.execute("SELECT 1 FROM resumes LIMIT 1")
        if isinstance(dsn, str):
            _RESUMES_TABLE_SEEN.add(dsn)
        return True
    except Exception:
        try:
            conn.rollback()
        except Exception:
            pass
        return False


def _parse_json_field(v):
    if not v:
        return v
    if isinstance(v, (dict, list)):
        return v
    try:
        return json.loads(v)
    except Exception:
        return v


def _changes_what_fits(method):
    """Jobs are checked against the resume: forget the one they were last checked against."""
    @functools.wraps(method)
    def run(*args, **kwargs):
        try:
            return method(*args, **kwargs)
        finally:
            from core.services.fit_rules import clear_context
            clear_context()
    return run


class MasterResumeService:
    """Resume registry. One active resume per user_id (per-NULL-user for legacy
    single-user data). History rows retained with active=FALSE.

    user_id=None preserves the original single-user/legacy behavior exactly
    (operates on the NULL-user_id rows, including the resume_data mirror) —
    existing local/unauthenticated deployments keep working unchanged.
    Passing a real user_id scopes every query to that user's own rows and
    never touches the legacy global mirror (see _sync_legacy_resume_data).
    """

    def get_active(self, user_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """The active resume of this user, or of whoever the current work is for.

        A caller that names no user inside a signed-in request or run gets that
        person's resume or None, never the unowned legacy one."""
        from core.ai import keys as ai_keys
        if user_id is None:
            user_id = ai_keys.current_user()
        # autocommit: reads, plus _claim_unowned's single UPDATE (its commit is then a no-op)
        conn = _conn(autocommit=True)
        try:
            if not _has_resumes_table(conn):
                logger.warning("[master_resume] resumes table missing (run migration 011_master_resume.sql); falling back to legacy resume_data")
                return self._legacy_fallback(conn) if user_id is None else None
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    "SELECT * FROM resumes WHERE active=TRUE AND user_id IS NOT DISTINCT FROM %s ORDER BY uploaded_at DESC LIMIT 1",
                    (user_id,),
                )
                row = cur.fetchone()
                if row is None and user_id is not None and self._claim_unowned(conn, user_id):
                    cur.execute(
                        "SELECT * FROM resumes WHERE active=TRUE AND user_id=%s ORDER BY uploaded_at DESC LIMIT 1",
                        (user_id,),
                    )
                    row = cur.fetchone()
                if row:
                    d = dict(row)
                    for k in ("parsed_json", "skills_json", "roles_json", "health_json"):
                        d[k] = _parse_json_field(d.get(k))
                    return d
                if user_id is not None:
                    # The only account also owns a pre-sign-in resume_data row, until
                    # it has a resume of its own (removing that must not revive this).
                    if ai_keys.single_user_id() == user_id:
                        cur.execute("SELECT 1 FROM resumes WHERE user_id=%s LIMIT 1", (user_id,))
                        if cur.fetchone() is None:
                            return self._legacy_fallback(conn)
                    return None
                # Legacy-only: no active row at all -> may be pre-migration data.
                cur.execute("SELECT COUNT(*) AS c FROM resumes WHERE user_id IS NULL")
                cnt = cur.fetchone()["c"] if cur.description else 0
                if cnt == 0:
                    return self._legacy_fallback(conn)
                return None
        finally:
            try:
                conn.close()
            except Exception:
                pass

    @staticmethod
    def _claim_unowned(conn, user_id: int) -> bool:
        """On a single-user install, give that user the resumes uploaded
        before sign-in existed (user_id NULL). Returns True if any moved.

        With two or more accounts nobody can tell whose they are, so they
        stay unowned."""
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT id FROM users ORDER BY id LIMIT 2")
                ids = [r[0] for r in cur.fetchall()]
                if ids != [user_id]:
                    return False
                cur.execute("SELECT 1 FROM resumes WHERE user_id=%s LIMIT 1", (user_id,))
                if cur.fetchone():
                    return False  # already has resumes of its own
                cur.execute("UPDATE resumes SET user_id=%s WHERE user_id IS NULL", (user_id,))
                moved = cur.rowcount
            conn.commit()
            if moved:
                logger.info("[master_resume] linked %d earlier resume(s) to the only account", moved)
            return moved > 0
        except Exception as e:
            conn.rollback()
            logger.warning("[master_resume] could not link earlier resumes: %s", type(e).__name__)
            return False

    def _legacy_fallback(self, conn) -> Optional[Dict[str, Any]]:
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT * FROM resume_data ORDER BY id DESC LIMIT 1")
                rd = cur.fetchone()
                if not rd:
                    return None
                rd = dict(rd)
                if rd.get("parse_status") != "success":
                    return None
                return {
                    "id": rd.get("id"),
                    "filename": rd.get("filename") or "legacy_resume",
                    "stored_path": rd.get("filename") or "",
                    "file_size": rd.get("file_size") or 0,
                    "status": "READY",
                    "active": True,
                    "uploaded_at": rd.get("uploaded_at"),
                    "parsed_at": rd.get("parsed_at"),
                    "parse_error": None,
                    "parsed_json": _parse_json_field(rd.get("parsed_json")),
                    "skills_json": _parse_json_field(rd.get("skills_json")),
                    "roles_json": _parse_json_field(rd.get("roles_json")),
                    "health_json": _parse_json_field(rd.get("health_json")),
                    "legacy": True,
                }
        except Exception:
            return None

    def list_all(self, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
        conn = _conn(autocommit=True)
        try:
            if not _has_resumes_table(conn):
                if user_id is not None:
                    return []
                active = self._legacy_fallback(conn)
                return [active] if active else []
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    "SELECT id, filename, stored_path, file_size, mime_type, status, active, uploaded_at, parsed_at, parse_error "
                    "FROM resumes WHERE user_id IS NOT DISTINCT FROM %s ORDER BY active DESC, uploaded_at DESC",
                    (user_id,),
                )
                return [dict(r) for r in cur.fetchall()]
        finally:
            try:
                conn.close()
            except Exception:
                pass

    def get_by_id(self, rid: int, user_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        conn = _conn(autocommit=True)
        try:
            if not _has_resumes_table(conn):
                return None
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT * FROM resumes WHERE id=%s AND user_id IS NOT DISTINCT FROM %s", (rid, user_id))
                row = cur.fetchone()
                if not row:
                    return None
                d = dict(row)
                for k in ("parsed_json", "skills_json", "roles_json", "health_json"):
                    d[k] = _parse_json_field(d.get(k))
                return d
        finally:
            try:
                conn.close()
            except Exception:
                pass

    @_changes_what_fits
    def upload(self, file_storage, user_id: Optional[int] = None) -> Dict[str, Any]:
        if not file_storage or not getattr(file_storage, "filename", None):
            raise ValueError("No file provided")
        orig = file_storage.filename
        # Reject path traversal in original name
        if ".." in orig or "/" in orig or "\\" in orig:
            # basename strips dirs, but explicit .. is malicious
            if ".." in orig:
                raise ValueError("Invalid filename")
        safe = _safe_filename(orig)
        ext = _ext(safe)
        if ext not in ALLOWED_EXTS:
            raise ValueError(f"Unsupported file type '.{ext or '(none)'}'. Allowed: {', '.join(sorted(ALLOWED_EXTS))}")
        try:
            data = file_storage.read()
        except Exception:
            raise ValueError("Could not read uploaded file")
        if not data:
            raise ValueError("Empty file")
        if len(data) > MAX_SIZE:
            raise ValueError(f"That file is {len(data) / 1048576:.0f} MB. Use one of up to {MAX_SIZE // 1048576} MB.")
        mime, _ = mimetypes.guess_type(safe)
        rdir = _resume_dir()
        rdir.mkdir(parents=True, exist_ok=True)
        stored_name = f"{uuid.uuid4().hex}_{safe}"
        stored_path = rdir / stored_name
        try:
            # Ensure stored path stays inside resume dir (no traversal)
            stored_path.resolve().relative_to(rdir.resolve())
        except Exception:
            raise ValueError("Invalid storage path")
        with open(stored_path, "wb") as f:
            f.write(data)
        file_size = len(data)
        uploaded_at = _now()

        conn = _conn()
        try:
            if not _has_resumes_table(conn):
                raise RuntimeError("resumes table missing (run migration 011_master_resume.sql)")
            with conn.cursor() as cur:
                cur.execute(
                    """INSERT INTO resumes (filename, stored_path, file_size, mime_type, status, active, uploaded_at, user_id)
                       VALUES (%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                    (safe, str(stored_path), file_size, mime or "application/octet-stream", "PROCESSING", False, uploaded_at, user_id),
                )
                rid = cur.fetchone()[0]
            conn.commit()
            self._keep_file(rid, data)

            # Parse with existing parser (do not rewrite architecture)
            parsed_json = None
            skills_json: Any = []
            roles_json: Any = []
            health_json = None
            parse_error = None
            parse_ok = False
            try:
                from agents.resume_parser_agent import ResumeParserAgent
                agent = ResumeParserAgent()
                parsed_obj = agent.parse_file(str(stored_path))
                if parsed_obj:
                    parsed = parsed_obj.model_dump() if hasattr(parsed_obj, "model_dump") else dict(parsed_obj.__dict__)
                    # Minimal validation: must have some content
                    if parsed and not any(parsed.get(k) for k in ("email", "phone", "experience", "education", "projects")):
                        parse_error = NOT_A_RESUME
                    elif parsed and (parsed.get("skills") or parsed.get("name") or parsed.get("experience")):
                        parse_ok = True
                        parsed_json = parsed
                        skills_json = parsed.get("skills") or []
                        roles_json = parsed.get("roles") or []
                        health_json = {"resume_parsed": True}
                    else:
                        parse_error = "Parser returned empty result"
                else:
                    parse_error = "Parser returned no result"
            except Exception as e:
                parse_error = str(e)[:2000]
                logger.warning("[master_resume] parse failed for %s: %s", safe, type(e).__name__)

            parsed_at = _now()
            if parse_ok:
                status = "READY"
                # Activate atomically: deactivate previous (this user's own
                # rows only), activate new.
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE resumes SET active=FALSE WHERE active=TRUE AND user_id IS NOT DISTINCT FROM %s",
                        (user_id,),
                    )
                    cur.execute(
                        """UPDATE resumes SET status=%s, parsed_at=%s, parse_error=%s,
                           parsed_json=%s, skills_json=%s, roles_json=%s, health_json=%s, active=TRUE
                           WHERE id=%s""",
                        (status, parsed_at, None,
                         json.dumps(parsed_json) if parsed_json else None,
                         json.dumps(skills_json) if skills_json is not None else None,
                         json.dumps(roles_json) if roles_json is not None else None,
                         json.dumps(health_json) if health_json else None, rid),
                    )
                conn.commit()
                # Legacy resume_data mirror + legacy file pointer are a single
                # GLOBAL row/file (pre-multi-user design). For a real
                # authenticated user, writing to them would silently wipe
                # every other user's cached resume (DELETE FROM resume_data
                # has no WHERE clause) and overwrite the shared
                # master_resume.* pointer file. Only do this for the
                # legacy/local single-user path (user_id is None).
                if user_id is None:
                    try:
                        _sync_legacy_resume_data(
                            filename=safe, file_size=file_size, uploaded_at=uploaded_at,
                            parsed_at=parsed_at, parsed_json=parsed_json or {},
                            skills_json=skills_json or [], roles_json=roles_json or [],
                            health_json=health_json or {},
                        )
                    except Exception as e:
                        logger.warning("[master_resume] legacy sync failed: %s", type(e).__name__)
                    try:
                        legacy_map = {"pdf": "master_resume.pdf", "docx": "master_resume.docx", "doc": "master_resume.docx", "txt": "master_resume.txt"}
                        legacy_name = legacy_map.get(ext)
                        if legacy_name:
                            legacy_path = _resume_dir() / legacy_name
                            shutil.copyfile(stored_path, legacy_path)
                    except Exception as e:
                        logger.warning("[master_resume] legacy mirror failed: %s", type(e).__name__)
            else:
                status = "FAILED"
                if not parse_error:
                    parse_error = "Resume parsing failed"
                with conn.cursor() as cur:
                    cur.execute(
                        "UPDATE resumes SET status=%s, parsed_at=%s, parse_error=%s WHERE id=%s",
                        (status, parsed_at, parse_error, rid),
                    )
                conn.commit()
                # Do NOT activate, previous remains active. Remove orphan file? Keep for debugging but not active.

            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT * FROM resumes WHERE id=%s", (rid,))
                row = dict(cur.fetchone())
                for k in ("parsed_json", "skills_json", "roles_json", "health_json"):
                    row[k] = _parse_json_field(row.get(k))
                return row
        finally:
            try:
                conn.close()
            except Exception:
                pass

    @staticmethod
    def _keep_file(resume_id: int, data: bytes) -> None:
        """Keep the file in the database too: the server's disk is wiped on a restart."""
        conn = _conn()
        try:
            with conn.cursor() as cur:
                cur.execute("INSERT INTO resume_files (resume_id, data) VALUES (%s,%s) "
                            "ON CONFLICT (resume_id) DO UPDATE SET data = EXCLUDED.data", (resume_id, data))
            conn.commit()
        except Exception as e:  # migration 035 not run yet
            conn.rollback()
            logger.warning("[master_resume] file not kept in the database: %s", type(e).__name__)
        finally:
            conn.close()

    def file_of(self, rec: Optional[Dict[str, Any]]) -> Optional[bytes]:
        """The uploaded file's bytes, from disk or the database. None when neither has it."""
        if not rec or not rec.get("id"):
            return None
        path = Path(rec.get("stored_path") or "")
        if rec.get("stored_path") and path.is_file():
            return path.read_bytes()
        conn = _conn()
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT data FROM resume_files WHERE resume_id = %s", (rec["id"],))
                row = cur.fetchone()
            conn.rollback()
            return bytes(row[0]) if row else None
        except Exception:
            conn.rollback()
            return None
        finally:
            conn.close()

    def active_file(self, user_id: Optional[int]) -> Optional[tuple]:
        """(file name, bytes) of this person's current resume, to attach to an email."""
        rec = self.get_active(user_id)
        data = self.file_of(rec)
        return (rec["filename"], data) if data else None

    @_changes_what_fits
    def reparse_active(self, user_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """Parse the active resume's stored file again with the current parser."""
        rec = self.get_active(user_id)
        if not rec or not rec.get("stored_path") or not Path(rec["stored_path"]).exists():
            return None
        from agents.resume_parser_agent import ResumeParserAgent
        parsed = ResumeParserAgent().parse_file(str(rec["stored_path"])).model_dump()
        conn = _conn()
        try:
            with conn.cursor() as cur:
                cur.execute(
                    """UPDATE resumes SET status='READY', parsed_at=%s, parse_error=NULL,
                       parsed_json=%s, skills_json=%s, roles_json=%s WHERE id=%s""",
                    (_now(), json.dumps(parsed, default=str), json.dumps(parsed.get("skills") or []),
                     json.dumps(parsed.get("roles") or []), rec["id"]),
                )
            conn.commit()
        finally:
            conn.close()
        return self.get_active(user_id)

    # ── Phase 41: structured manual editing (parser untouched) ──

    # Editable sections mirror the stored parsed_json shape exactly; unknown
    # top-level keys and unknown item subfields pass through verbatim.
    _EDIT_STR_FIELDS = ("name", "email", "phone", "linkedin", "github", "portfolio")
    _EDIT_LIST_STR_FIELDS = ("skills", "roles", "certifications")
    _EDIT_SECTIONS = ("experience", "projects", "education")
    _MAX_PARSED_BYTES = 512 * 1024

    @staticmethod
    def _validate_parsed_update(parsed: Any) -> tuple[bool, str, Dict[str, Any]]:
        """Validate an edited parsed_json. Returns (ok, error, cleaned)."""
        if not isinstance(parsed, dict):
            return False, "parsed_json must be an object", {}
        if not parsed:
            return False, "parsed_json must not be empty", {}
        try:
            size = len(json.dumps(parsed))
        except Exception:
            return False, "parsed_json must be JSON-serializable", {}
        if size > MasterResumeService._MAX_PARSED_BYTES:
            return False, f"parsed_json exceeds {MasterResumeService._MAX_PARSED_BYTES} bytes", {}
        cleaned: Dict[str, Any] = dict(parsed)
        for key in MasterResumeService._EDIT_STR_FIELDS:
            if key in cleaned and cleaned[key] is not None and not isinstance(cleaned[key], str):
                return False, f"{key} must be a string", {}
        for key in MasterResumeService._EDIT_LIST_STR_FIELDS:
            if key in cleaned:
                val = cleaned[key]
                if not isinstance(val, list):
                    return False, f"{key} must be an array of strings", {}
                cleaned[key] = [str(x).strip() for x in val if str(x).strip()]
        for key in MasterResumeService._EDIT_SECTIONS:
            if key in cleaned:
                val = cleaned[key]
                if not isinstance(val, list):
                    return False, f"{key} must be an array of objects", {}
                items = []
                for it in val:
                    if not isinstance(it, dict):
                        return False, f"{key} items must be objects", {}
                    it = dict(it)
                    if "bullets" in it and isinstance(it.get("description"), str):
                        from core.services.contacts.drafts import done_in
                        it["bullets"] = done_in({"description": it["description"]})  # the page edits the description
                    items.append(it)
                cleaned[key] = items
        return True, "", cleaned

    @_changes_what_fits
    def update_structured(self, parsed: Dict[str, Any], version: int, user_id: Optional[int] = None) -> Dict[str, Any]:
        """Apply a manual structured edit to the ACTIVE resume (Phase 41).

        Optimistic concurrency: the write commits only when the stored
        version still equals `version` (atomic check-and-set); otherwise a
        ValueError("version_conflict") is raised and nothing is written.
        Merges validated editable sections over the stored parsed_json
        (unknown keys pass through); re-derives skills/roles/health
        deterministically (no LLM, no parser); re-syncs the legacy mirror
        and invalidates caches like upload does. History is safe: per
        application tailored files/rows are never touched — only the live
        active row changes.
        """
        if not isinstance(version, int) or isinstance(version, bool):
            raise ValueError("version must be an integer")
        ok, err, cleaned = self._validate_parsed_update(parsed)
        if not ok:
            raise ValueError(err)
        conn = _conn()
        try:
            if not _has_resumes_table(conn):
                raise RuntimeError("resumes table missing (run migration 011_master_resume.sql)")
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    "SELECT * FROM resumes WHERE active=TRUE AND user_id IS NOT DISTINCT FROM %s ORDER BY uploaded_at DESC LIMIT 1",
                    (user_id,),
                )
                row = cur.fetchone()
                if not row:
                    raise LookupError("no active resume")
                current = dict(row)
                stored = _parse_json_field(current.get("parsed_json")) or {}
                if not isinstance(stored, dict):
                    stored = {}
                merged = dict(stored)
                # Overlay ONLY validated editable sections; stored unknown keys
                # (evidence, quality_*, scored_roles, ...) are preserved from
                # storage, and unknown payload keys are ignored (full-object
                # round-trip clients resend them, storage remains canonical).
                for key in (self._EDIT_STR_FIELDS + tuple(self._EDIT_LIST_STR_FIELDS) + self._EDIT_SECTIONS):
                    if key in cleaned:
                        merged[key] = cleaned[key]
                skills = list(merged.get("skills") or [])
                roles = list(merged.get("roles") or [])
                health = {"resume_parsed": True} if merged else {"resume_parsed": False}
                now = _now()
                cur.execute(
                    """UPDATE resumes SET parsed_json=%s, skills_json=%s, roles_json=%s,
                            health_json=%s, version=version+1, updated_at=%s
                       WHERE id=%s AND version=%s""",
                    (json.dumps(merged), json.dumps(skills), json.dumps(roles),
                     json.dumps(health), now, current["id"], int(version)),
                )
                if cur.rowcount == 0:
                    conn.rollback()
                    raise ValueError("version_conflict")
                cur.execute("SELECT * FROM resumes WHERE id=%s", (current["id"],))
                updated = dict(cur.fetchone())
            conn.commit()
            for k in ("parsed_json", "skills_json", "roles_json", "health_json"):
                updated[k] = _parse_json_field(updated.get(k))
            if user_id is None:
                # See upload(): legacy mirror is a single global row, never
                # touch it for a real multi-user request.
                try:
                    _sync_legacy_resume_data(
                        filename=updated.get("filename") or "resume",
                        file_size=updated.get("file_size") or 0,
                        uploaded_at=updated.get("uploaded_at"),
                        parsed_at=updated.get("parsed_at"),
                        parsed_json=merged,
                        skills_json=skills, roles_json=roles, health_json=health,
                    )
                except Exception as e:
                    logger.warning("[master_resume] legacy sync after edit failed: %s", type(e).__name__)
            return updated
        finally:
            try:
                conn.close()
            except Exception:
                pass

    @_changes_what_fits
    def remove_active(self, user_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        conn = _conn()
        try:
            if not _has_resumes_table(conn):
                raise RuntimeError("resumes table missing (run migration 011_master_resume.sql)")
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    "SELECT * FROM resumes WHERE active=TRUE AND user_id IS NOT DISTINCT FROM %s LIMIT 1",
                    (user_id,),
                )
                row = cur.fetchone()
                if not row:
                    return None
                row = dict(row)
                cur.execute("UPDATE resumes SET active=FALSE, status='INACTIVE' WHERE id=%s", (row["id"],))
                if user_id is not None:  # removed means gone: what it said and the file, not only the switch
                    cur.execute("UPDATE resumes SET parsed_json=NULL, skills_json=NULL, roles_json=NULL, health_json=NULL WHERE id=%s", (row["id"],))
                    cur.execute("SELECT to_regclass('resume_files') IS NOT NULL AS there")
                    if cur.fetchone()["there"]:
                        cur.execute("DELETE FROM resume_files WHERE resume_id=%s", (row["id"],))
            conn.commit()
            if user_id is not None:
                from core.services.auth_service import forget_files
                forget_files([row.get("stored_path")])
            # Legacy global cache/pointer files only apply to the legacy
            # single-user path; never wipe them on behalf of a real user.
            if user_id is None:
                try:
                    _clear_legacy_resume_data()
                    for n in ("master_resume.pdf", "master_resume.docx", "master_resume.txt"):
                        try:
                            p = _resume_dir() / n
                            if p.exists():
                                p.unlink()
                        except Exception:
                            pass
                except Exception as e:
                    logger.warning("[master_resume] remove invalidate failed: %s", type(e).__name__)
            for k in ("parsed_json", "skills_json", "roles_json", "health_json"):
                row[k] = _parse_json_field(row.get(k))
            return row
        finally:
            try:
                conn.close()
            except Exception:
                pass


def _sync_legacy_resume_data(filename, file_size, uploaded_at, parsed_at, parsed_json, skills_json, roles_json, health_json) -> None:
    """TEST-aware mirror of active resume into resume_data (no runtime DDL). Clears caches."""
    import json as _json
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM resume_data")
            cur.execute(
                """INSERT INTO resume_data
                   (filename, file_size, uploaded_at, parsed_at, parse_status, parsed_json, skills_json, roles_json, health_json)
                   VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s)""",
                (filename, file_size, uploaded_at, parsed_at, "success",
                 _json.dumps(parsed_json) if isinstance(parsed_json, (dict, list)) else parsed_json,
                 _json.dumps(skills_json) if isinstance(skills_json, (dict, list)) else skills_json,
                 _json.dumps(roles_json) if isinstance(roles_json, (dict, list)) else roles_json,
                 _json.dumps(health_json) if isinstance(health_json, (dict, list)) else health_json),
            )
        conn.commit()
    finally:
        try:
            conn.close()
        except Exception:
            pass
    # Clear singleton caches (production pool) so stale reads do not persist
    try:
        from db.db_client import get_db
        db = get_db()
        db._cache_clear("resume_data")
        db._disk_invalidate("resume_data")
        try:
            db._disk_invalidate("candidate_intelligence")
        except Exception:
            pass
    except Exception:
        pass


def _clear_legacy_resume_data() -> None:
    conn = _conn()
    try:
        with conn.cursor() as cur:
            cur.execute("DELETE FROM resume_data")
        conn.commit()
    finally:
        try:
            conn.close()
        except Exception:
            pass
    try:
        from db.db_client import get_db
        db = get_db()
        db._cache_clear("resume_data")
        db._disk_invalidate("resume_data")
        try:
            db._disk_invalidate("candidate_intelligence")
        except Exception:
            pass
    except Exception:
        pass


def get_master_resume_service() -> MasterResumeService:
    return MasterResumeService()
