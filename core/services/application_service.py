"""
Application Service — Phase 7 P0
===============================

Direct PostgreSQL via DATABASE_URL (psycopg2, pooled by db.pg_pool), no DBClient._conn.
All lifecycle operations are single transactions with SELECT FOR UPDATE.
"""

from __future__ import annotations

import json
import os
from datetime import date, datetime, timezone
from typing import Any, Dict, List, Optional

from psycopg2.extras import RealDictCursor

from core.services import my_jobs

DATABASE_URL = os.getenv("DATABASE_URL", "")
# Production database that must never be used as test DB.
_PRODUCTION_DB = "neondb"


def _is_production_db(url: str) -> bool:
    try:
        from urllib.parse import urlparse
        db = urlparse(url).path.lstrip("/").split("?")[0].split("/")[0]
        return db == _PRODUCTION_DB
    except Exception:
        return "/neondb" in url


def _resolve_database_url() -> str:
    """Resolve DB URL with TEST_DATABASE_URL override for isolated tests.

    In test mode, TEST_DATABASE_URL is checked first.  If present, it MUST be
    isolated (not contain production database).  Otherwise DATABASE_URL is used.
    """
    test_url = os.getenv("TEST_DATABASE_URL", "")
    if test_url:
        if _is_production_db(test_url):
            raise RuntimeError(
                "TEST_DATABASE_URL must be isolated — points to production database 'neondb'. "
                "Use a disposable test database (e.g. applyr_test), never production neondb."
            )
        if test_url == DATABASE_URL and DATABASE_URL:
            raise RuntimeError("TEST_DATABASE_URL must not equal DATABASE_URL (production). Use an isolated test database.")
        return test_url
    # No TEST_DATABASE_URL — caller gets production URL, but guard in tests/conftest
    # will refuse to run integration tests without explicit isolation.
    env_url = os.getenv("DATABASE_URL", "")
    return env_url or DATABASE_URL

ALLOWED_STATES = {"DISCOVERED", "PREPARING", "READY_TO_APPLY", "APPLIED", "SCREENING", "INTERVIEW", "FINAL", "OFFER", "CLOSED"}
ALLOWED_TRANSITIONS = {
    "DISCOVERED": {"PREPARING"},
    "PREPARING": {"READY_TO_APPLY", "DISCOVERED"},
    "READY_TO_APPLY": {"APPLIED", "PREPARING"},
    "APPLIED": {"SCREENING", "INTERVIEW", "CLOSED"},
    "SCREENING": {"INTERVIEW", "CLOSED"},
    "INTERVIEW": {"FINAL", "OFFER", "CLOSED"},
    "FINAL": {"OFFER", "CLOSED"},
    "OFFER": {"CLOSED"},
    "CLOSED": set(),
}
ALLOWED_OUTCOMES = {"NONE", "REJECTED", "WITHDRAWN", "EXPIRED", "ACCEPTED", "DECLINED", "UNKNOWN"}
ALLOWED_EVENT_TYPES = {
    "discovered", "opened", "shortlisted", "preparing", "resume_generated", "cover_generated",
    "application_started", "application_submitted", "application_recorded_externally",
    "autofill_started", "autofill_completed", "autofill_failed", "autofill_cancelled",
    "send_failed", "withdrawn", "expired", "closed", "note",
    "screening_started", "interview_scheduled", "interview_completed", "final_stage_reached",
    "offer_received", "application_withdrawn", "follow_up_sent", "recruiter_response",
    "screening", "interview", "final", "offer"
}
# Generic endpoint allow-list — only informational, never lifecycle transitions
GENERIC_ALLOWED_EVENTS = {"note", "recruiter_response"}

# Lifecycle state -> application event mapping for patch_state().
# Event vocabulary is intentionally distinct from lifecycle states: most states
# happen to match their lowercase event name, but READY_TO_APPLY and APPLIED
# do not exist as event types (the DB CHECK constraint rejects them), so they
# map to the existing events that already describe those transitions elsewhere
# ('application_started' is informational; 'application_submitted' is the same
# event apply_application() records). Never expand the DB constraint for this.
STATE_EVENT_MAP = {
    "READY_TO_APPLY": "application_started",
    "APPLIED": "application_submitted",
}

TERMINAL_OUTCOMES = {"REJECTED", "WITHDRAWN", "EXPIRED", "ACCEPTED", "DECLINED"}


# ── Applications board (PRD phase 3) ──────────────────────────────────────
# Five columns over the existing states. Moves forward go through the transitions
# the state machine allows; a move back corrects a mistake (ApplicationService.put_back).
BOARD_COLUMNS = {
    "saved": ("DISCOVERED", "PREPARING", "READY_TO_APPLY"),
    "applied": ("APPLIED", "SCREENING"),
    "interview": ("INTERVIEW", "FINAL"),
    "offer": ("OFFER",),
    "closed": ("CLOSED",),
}
BOARD_ORDER = ["saved", "applied", "interview", "offer", "closed"]


BACK_TO = {"saved": "PREPARING", "applied": "APPLIED", "interview": "INTERVIEW", "offer": "OFFER"}
# What a stage leaves in the history. Moving back before it takes these out again, so a
# wrong click doesn't count as an interview in the numbers.
_STAGE_EVENTS = {
    "applied": ["application_submitted", "application_recorded_externally", "screening", "screening_started"],
    "interview": ["interview", "final", "final_stage_reached"],
    "offer": ["offer", "offer_received"],
    "closed": ["closed", "withdrawn", "expired", "application_withdrawn"],
}


def board_column(state: str) -> str:
    for col, states in BOARD_COLUMNS.items():
        if state in states:
            return col
    return "saved"


def board_steps(state: str, column: str, outcome: Optional[str] = None) -> List[tuple]:
    """The steps that move an application in `state` to board `column`.

    Each step is ("state", NEW_STATE), ("apply",), ("outcome", OUTCOME) or ("back", COLUMN).
    Raises ValueError for closing without a final outcome."""
    if column not in BOARD_COLUMNS:
        raise ValueError(f"Unknown column: {column}")
    here = board_column(state)
    if here == column:
        return []
    if column == "closed":
        if outcome not in TERMINAL_OUTCOMES:
            raise ValueError("Choose how it ended: " + ", ".join(sorted(TERMINAL_OUTCOMES)))
        return [("outcome", outcome)]
    if BOARD_ORDER.index(column) < BOARD_ORDER.index(here):
        return [("back", column)]
    steps, cur = [], state
    if here == "saved":
        if cur == "DISCOVERED":
            steps.append(("state", "PREPARING"))
            cur = "PREPARING"
        steps.append(("apply",))
        cur = "APPLIED"
    if column == "applied":
        return steps
    if board_column(cur) == "applied":
        steps.append(("state", "INTERVIEW"))
        cur = "INTERVIEW"
    if column == "offer":
        steps.append(("state", "OFFER"))
    return steps


def _conn(autocommit: bool = False):
    """A pooled connection (db.pg_pool) to the resolved URL; close() returns it to the pool."""
    from db import pg_pool
    url = _resolve_database_url()
    if not url:
        raise RuntimeError("DATABASE_URL not set (and TEST_DATABASE_URL not set for tests)")
    return pg_pool.connect(url, autocommit=autocommit)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class NotFoundError(ValueError):
    """No such record for this user: missing and someone else's look the same."""


class ApplicationService:
    def create_application(self, job_id: int, application_method: str = "MANUAL", candidate_id: str = "primary_candidate", user_id: Optional[int] = None) -> Dict[str, Any]:
        conn = _conn()
        try:
            with conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    # Lock job row to prevent concurrent duplicate creation
                    cur.execute(f"SELECT id, title, company FROM jobs j WHERE id = %s{my_jobs.visible('j', user_id)} FOR UPDATE", (job_id,))
                    job = cur.fetchone()
                    if not job:
                        raise ValueError("Job not found")
                    # Check for open application -- scoped to this user: the
                    # shared discovery pool means many users may each have
                    # their own independent application to the same job.
                    cur.execute(
                        "SELECT id, current_state FROM applications WHERE job_id = %s AND user_id IS NOT DISTINCT FROM %s AND current_state != 'CLOSED' FOR UPDATE",
                        (job_id, user_id),
                    )
                    open_row = cur.fetchone()
                    if open_row:
                        raise ValueError("Open application already exists for this job (409)")

                    # Determine attempt number -- per user, not global across the shared pool
                    cur.execute(
                        "SELECT COALESCE(MAX(attempt_number),0) FROM applications WHERE job_id = %s AND user_id IS NOT DISTINCT FROM %s",
                        (job_id, user_id),
                    )
                    max_attempt = cur.fetchone()["coalesce"] or 0
                    attempt = int(max_attempt) + 1
                    # Find this user's own previous attempt at this job, if any
                    cur.execute(
                        "SELECT id FROM applications WHERE job_id = %s AND user_id IS NOT DISTINCT FROM %s ORDER BY attempt_number DESC LIMIT 1",
                        (job_id, user_id),
                    )
                    prev = cur.fetchone()
                    prev_id = prev["id"] if prev else None
                    # Provenance: this user's active master resume at creation (nullable, history preserved)
                    resume_id = None
                    try:
                        from core.services.master_resume_service import get_master_resume_service
                        active = get_master_resume_service().get_active(user_id=user_id)
                        if active and active.get("id") and not active.get("legacy"):
                            resume_id = int(active["id"])
                    except Exception:
                        resume_id = None
                    try:
                        cur.execute(
                            """INSERT INTO applications (job_id, attempt_number, previous_application_id, candidate_id, job_title_snapshot, company_snapshot, current_state, last_state_change_at, created_at, resume_id, user_id)
                               VALUES (%s,%s,%s,%s,%s,%s,'PREPARING',%s,%s,%s,%s) RETURNING id""",
                            (job_id, attempt, prev_id, candidate_id, job["title"], job["company"], _now(), _now(), resume_id, user_id),
                        )
                    except Exception as e:
                        if "resume_id" in str(e).lower() or "column" in str(e).lower():
                            cur.execute(
                                """INSERT INTO applications (job_id, attempt_number, previous_application_id, candidate_id, job_title_snapshot, company_snapshot, current_state, last_state_change_at, created_at, user_id)
                                   VALUES (%s,%s,%s,%s,%s,%s,'PREPARING',%s,%s,%s) RETURNING id""",
                                (job_id, attempt, prev_id, candidate_id, job["title"], job["company"], _now(), _now(), user_id),
                            )
                        else:
                            raise
                    app_id = cur.fetchone()["id"]
                    cur.execute(
                        "INSERT INTO application_events (application_id, event_type, timestamp, actor, payload) VALUES (%s,'preparing',%s,'user',%s)",
                        (app_id, _now(), json.dumps({"job_id": job_id})),
                    )
                    cur.execute(
                        "INSERT INTO application_outcomes (application_id, outcome) VALUES (%s,'NONE') ON CONFLICT DO NOTHING",
                        (app_id,),
                    )
                    # Fetch created row within same transaction
                    cur.execute("SELECT * FROM applications WHERE id = %s", (app_id,))
                    return cur.fetchone()
        finally:
            conn.close()

    def get_application(self, app_id: int, user_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        conn = _conn(autocommit=True)
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT * FROM applications WHERE id = %s AND user_id IS NOT DISTINCT FROM %s", (app_id, user_id))
                return cur.fetchone()
        finally:
            conn.close()

    def list_applications(self, limit: int = 50, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
        conn = _conn(autocommit=True)
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    "SELECT * FROM applications WHERE user_id IS NOT DISTINCT FROM %s ORDER BY created_at DESC LIMIT %s",
                    (user_id, limit),
                )
                return cur.fetchall()
        finally:
            conn.close()

    def board(self, user_id: Optional[int] = None, limit: int = 500) -> Dict[str, Any]:
        """This user's applications grouped into the five board columns."""
        conn = _conn(autocommit=True)
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute(
                    "SELECT a.id, a.job_id, a.current_state, a.job_title_snapshot, a.company_snapshot, "
                    f"a.created_at, a.submitted_at, a.last_state_change_at, {self._deadline(cur)} AS deadline, "
                    "(SELECT MIN(i.scheduled_at) FROM interviews i WHERE i.application_id = a.id AND i.status = 'SCHEDULED' "
                    " AND i.scheduled_at >= to_char(NOW() AT TIME ZONE 'UTC', 'YYYY-MM-DD')) AS next_interview, o.outcome, o.reason AS outcome_reason, "
                    "j.location, j.url, j.closed_at AS job_closed_at "
                    "FROM applications a LEFT JOIN application_outcomes o ON o.application_id = a.id "
                    "LEFT JOIN jobs j ON j.id = a.job_id "
                    "WHERE a.user_id IS NOT DISTINCT FROM %s ORDER BY a.last_state_change_at DESC NULLS LAST LIMIT %s",
                    (user_id, limit),
                )
                rows = cur.fetchall()
        finally:
            conn.close()
        cols: Dict[str, list] = {c: [] for c in BOARD_ORDER}
        for r in rows:
            d = {k: (v.isoformat() if hasattr(v, "isoformat") else v) for k, v in dict(r).items()}
            d["column"] = board_column(d["current_state"])
            cols[d["column"]].append(d)
        return {"columns": cols, "order": BOARD_ORDER, "total": len(rows)}

    @staticmethod
    def _deadline(cur) -> str:
        cur.execute("SELECT 1 FROM information_schema.columns WHERE table_name = 'applications' AND column_name = 'deadline'")
        return "a.deadline" if cur.fetchone() else "NULL::date"  # before migration 040

    def move_to_column(self, app_id: int, column: str, outcome: Optional[str] = None,
                       reason: Optional[str] = None, user_id: Optional[int] = None) -> Dict[str, Any]:
        """Move an application to a board column, step by step through the lifecycle."""
        app_row = self.get_application(app_id, user_id=user_id)
        if not app_row:
            raise ValueError("Application not found")
        for step in board_steps(app_row["current_state"], column, outcome):
            if step[0] == "state":
                self.patch_state(app_id, step[1], user_id=user_id)
            elif step[0] == "apply":
                self.apply_application(app_id, submitted_at=self._applied_before(app_id), user_id=user_id)
            elif step[0] == "back":
                self.put_back(app_id, step[1], user_id=user_id)
            else:
                self.set_outcome(app_id, step[1], reason=reason, user_id=user_id)
        return self.get_application(app_id, user_id=user_id)  # type: ignore

    @staticmethod
    def _applied_before(app_id: int) -> Optional[str]:
        """When it was applied for, if it was moved back to Saved just now: pressing Undo must not make that today."""
        conn = _conn(autocommit=True)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT payload FROM application_events WHERE application_id = %s AND event_type = 'note' AND payload LIKE '%%moved_back_to%%' "
                            "AND timestamp > %s::timestamptz - INTERVAL '10 minutes' ORDER BY id DESC LIMIT 1", (app_id, _now()))
                row = cur.fetchone()
                return json.loads(row[0]).get("applied_at") if row else None
        finally:
            conn.close()

    def put_back(self, app_id: int, column: str, user_id: Optional[int] = None) -> None:
        """Undo: return an application to an earlier column, or reopen a closed one."""
        later = [e for c in BOARD_ORDER[BOARD_ORDER.index(column) + 1:] for e in _STAGE_EVENTS[c]]
        conn = _conn()
        try:
            with conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT job_id, submitted_at FROM applications WHERE id = %s AND user_id IS NOT DISTINCT FROM %s FOR UPDATE", (app_id, user_id))
                row = cur.fetchone()
                if not row:
                    raise NotFoundError("Application not found")
                cur.execute("SELECT 1 FROM applications WHERE job_id = %s AND user_id IS NOT DISTINCT FROM %s AND current_state <> 'CLOSED' AND id <> %s",
                            (row["job_id"], user_id, app_id))
                if cur.fetchone():
                    raise ValueError("You've saved this job again since. Carry on with that one.")
                cur.execute("DELETE FROM application_events WHERE application_id = %s AND event_type = ANY(%s)", (app_id, later))
                cur.execute("UPDATE application_outcomes SET outcome = 'NONE', decided_at = NULL, reason = NULL WHERE application_id = %s", (app_id,))
                sent = None if column == "saved" else row["submitted_at"] or _now()
                cur.execute("UPDATE applications SET current_state = %s, last_state_change_at = %s, submitted_at = %s WHERE id = %s",
                            (BACK_TO[column], _now(), sent, app_id))
                if sent and not row["submitted_at"]:
                    cur.execute("INSERT INTO application_events (application_id, event_type, timestamp, actor) VALUES (%s,'application_submitted',%s,'user')", (app_id, _now()))
                cur.execute("INSERT INTO application_events (application_id, event_type, timestamp, actor, payload) VALUES (%s,'note',%s,'user',%s)",
                            (app_id, _now(), json.dumps({"moved_back_to": column, "applied_at": str(row["submitted_at"]) if row["submitted_at"] else None})))
        finally:
            conn.close()

    def remove(self, app_id: int, user_id: Optional[int] = None) -> None:
        """Take a saved job off the board. One that was sent stays: it is part of the person's history."""
        conn = _conn()
        try:
            with conn, conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT current_state FROM applications WHERE id = %s AND user_id IS NOT DISTINCT FROM %s FOR UPDATE", (app_id, user_id))
                row = cur.fetchone()
                if not row:
                    raise NotFoundError("Application not found")
                if board_column(row["current_state"]) != "saved":
                    raise ValueError("Only a saved job can be removed. Move it back to Saved first, or close it.")
                cur.execute("DELETE FROM applications WHERE id = %s", (app_id,))
        finally:
            conn.close()

    def detail(self, app_id: int, user_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        """An application with its outcome, its board column and what is known about the job."""
        conn = _conn(autocommit=True)
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                cur.execute("SELECT a.*, COALESCE(o.outcome, 'NONE') AS outcome, o.reason AS outcome_reason, j.url, j.location, j.closed_at AS job_closed_at "
                            "FROM applications a LEFT JOIN application_outcomes o ON o.application_id = a.id LEFT JOIN jobs j ON j.id = a.job_id "
                            "WHERE a.id = %s AND a.user_id IS NOT DISTINCT FROM %s", (app_id, user_id))
                row = cur.fetchone()
        finally:
            conn.close()
        if not row:
            return None
        out = {**row, "column": board_column(row["current_state"])}
        if out.get("deadline"):
            out["deadline"] = out["deadline"].isoformat()
        return out

    def save_details(self, app_id: int, details: Dict[str, Any], user_id: Optional[int] = None) -> Dict[str, Any]:
        """Keep the person's notes, deadline and pay. Only what is named changes."""
        keep: Dict[str, Any] = {}
        for key, most in (("notes", 5000), ("pay", 100)):
            if key in details:
                text = str(details[key] or "").strip()
                if len(text) > most:
                    raise ValueError(f"That's too long: {most:,} characters at most.")
                keep[key] = text or None
        if "deadline" in details:
            try:
                keep["deadline"] = date.fromisoformat(str(details["deadline"])) if details["deadline"] else None
            except ValueError:
                raise ValueError("That isn't a valid date.") from None
        conn = _conn()
        try:
            with conn, conn.cursor() as cur:
                if keep:
                    cur.execute(f"UPDATE applications SET {', '.join(f'{k} = %s' for k in keep)} WHERE id = %s AND user_id IS NOT DISTINCT FROM %s",
                                (*keep.values(), app_id, user_id))
        finally:
            conn.close()
        row = self.detail(app_id, user_id)
        if not row:
            raise NotFoundError("Application not found")
        return row

    def applied_to(self, job_id: int, user_id: Optional[int] = None) -> Dict[str, Any]:
        """"I've applied": the open application for this job, or a new one, moved to Applied."""
        conn = _conn(autocommit=True)
        try:
            with conn.cursor() as cur:
                cur.execute("SELECT id, current_state FROM applications WHERE job_id = %s AND user_id IS NOT DISTINCT FROM %s AND current_state <> 'CLOSED' "
                            "ORDER BY id DESC LIMIT 1", (job_id, user_id))
                row = cur.fetchone()
        finally:
            conn.close()
        app_id = row[0] if row else self.create_application(job_id, user_id=user_id)["id"]
        if row and board_column(row[1]) != "saved":
            return self.get_application(app_id, user_id=user_id)  # type: ignore
        return self.move_to_column(app_id, "applied", user_id=user_id)

    def get_timeline(self, app_id: int, user_id: Optional[int] = None) -> List[Dict[str, Any]]:
        conn = _conn(autocommit=True)
        try:
            with conn.cursor(cursor_factory=RealDictCursor) as cur:
                # Ownership check first: never leak another user's event timeline.
                cur.execute("SELECT 1 FROM applications WHERE id = %s AND user_id IS NOT DISTINCT FROM %s", (app_id, user_id))
                if not cur.fetchone():
                    return []
                cur.execute("SELECT * FROM application_events WHERE application_id = %s ORDER BY timestamp ASC", (app_id,))
                return cur.fetchall()
        finally:
            conn.close()

    def patch_state(self, app_id: int, new_state: str, user_id: Optional[int] = None) -> Dict[str, Any]:
        if new_state not in ALLOWED_STATES:
            raise ValueError(f"Invalid state: {new_state}")
        conn = _conn()
        try:
            with conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(
                        "SELECT current_state FROM applications WHERE id = %s AND user_id IS NOT DISTINCT FROM %s FOR UPDATE",
                        (app_id, user_id),
                    )
                    row = cur.fetchone()
                    if not row:
                        raise ValueError("Application not found")
                    cur_state = row["current_state"]
                    if new_state == cur_state:
                        return self.get_application(app_id, user_id=user_id)  # type: ignore
                    allowed = ALLOWED_TRANSITIONS.get(cur_state, set())
                    if new_state not in allowed:
                        raise ValueError(f"Invalid transition {cur_state} -> {new_state}. Allowed: {allowed}")
                    # CLOSED requires outcome != NONE (UNKNOWN is valid per correction)
                    if new_state == "CLOSED":
                        cur.execute("SELECT outcome FROM application_outcomes WHERE application_id = %s", (app_id,))
                        out = cur.fetchone()
                        if not out or out["outcome"] == "NONE":
                            raise ValueError("CLOSED requires a valid final outcome (REJECTED/WITHDRAWN/EXPIRED/ACCEPTED/DECLINED/UNKNOWN)")
                    cur.execute("UPDATE applications SET current_state = %s, last_state_change_at = %s WHERE id = %s", (new_state, _now(), app_id))
                    # States are NOT event types: map to the existing event vocabulary
                    # (DB CHECK rejects lowercase states like 'ready_to_apply').
                    event_type = STATE_EVENT_MAP.get(new_state, new_state.lower())
                    if event_type not in ALLOWED_EVENT_TYPES:
                        raise ValueError(f"No valid event for transition {cur_state} -> {new_state}")
                    cur.execute("INSERT INTO application_events (application_id, event_type, timestamp, actor) VALUES (%s,%s,%s,'user')", (app_id, event_type, _now()))
            return self.get_application(app_id, user_id=user_id)  # type: ignore
        finally:
            conn.close()

    def apply_application(self, app_id: int, application_method: str = "MANUAL", match_snapshot: Optional[str] = None, priority_snapshot: Optional[str] = None, submitted_at: Optional[str] = None, user_id: Optional[int] = None) -> Dict[str, Any]:
        conn = _conn()
        try:
            with conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(
                        "SELECT current_state, submitted_at FROM applications WHERE id = %s AND user_id IS NOT DISTINCT FROM %s FOR UPDATE",
                        (app_id, user_id),
                    )
                    row = cur.fetchone()
                    if not row:
                        raise ValueError("Application not found")
                    if row["current_state"] not in ("READY_TO_APPLY", "PREPARING"):
                        # Allow PREPARING -> APPLIED via direct apply for manual external?
                        # For P0, require READY_TO_APPLY, but MANUAL can bypass via dedicated method
                        raise ValueError(f"Cannot apply from state {row['current_state']}")
                    if row["submitted_at"] is not None:
                        raise ValueError("Already submitted")
                    now = submitted_at or _now()
                    # Capture snapshots immutably (only if not already set)
                    cur.execute("SELECT match_snapshot FROM applications WHERE id = %s", (app_id,))
                    existing_snap = cur.fetchone()
                    # Only set snapshots if not already set
                    if existing_snap and not existing_snap["match_snapshot"] and match_snapshot:
                        cur.execute("UPDATE applications SET match_snapshot = %s, priority_snapshot = %s WHERE id = %s", (match_snapshot, priority_snapshot, app_id))
                    cur.execute("UPDATE applications SET current_state='APPLIED', last_state_change_at=%s, submitted_at=%s WHERE id=%s", (_now(), now, app_id))
                    cur.execute("INSERT INTO application_events (application_id, event_type, timestamp, actor) VALUES (%s,'application_submitted',%s,'user')", (app_id, _now()))
            return self.get_application(app_id, user_id=user_id)  # type: ignore
        finally:
            conn.close()

    def record_external(self, job_id: int, submitted_at: Optional[str] = None, user_id: Optional[int] = None) -> Dict[str, Any]:
        # Creates application directly as APPLIED with MANUAL method
        conn = _conn()
        try:
            with conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(f"SELECT id, title, company FROM jobs j WHERE id = %s{my_jobs.visible('j', user_id)} FOR UPDATE", (job_id,))
                    job = cur.fetchone()
                    if not job:
                        raise ValueError("Job not found")
                    cur.execute(
                        "SELECT id FROM applications WHERE job_id = %s AND user_id IS NOT DISTINCT FROM %s AND current_state != 'CLOSED' FOR UPDATE",
                        (job_id, user_id),
                    )
                    if cur.fetchone():
                        raise ValueError("Open application already exists")
                    cur.execute(
                        "SELECT COALESCE(MAX(attempt_number),0) FROM applications WHERE job_id = %s AND user_id IS NOT DISTINCT FROM %s",
                        (job_id, user_id),
                    )
                    attempt = int(cur.fetchone()["coalesce"] or 0) + 1
                    cur.execute(
                        "SELECT id FROM applications WHERE job_id = %s AND user_id IS NOT DISTINCT FROM %s ORDER BY attempt_number DESC LIMIT 1",
                        (job_id, user_id),
                    )
                    prev = cur.fetchone()
                    prev_id = prev["id"] if prev else None
                    now = submitted_at or _now()
                    resume_id = None
                    try:
                        from core.services.master_resume_service import get_master_resume_service
                        active = get_master_resume_service().get_active(user_id=user_id)
                        if active and active.get("id") and not active.get("legacy"):
                            resume_id = int(active["id"])
                    except Exception:
                        resume_id = None
                    try:
                        cur.execute(
                            """INSERT INTO applications (job_id, attempt_number, previous_application_id, candidate_id, job_title_snapshot, company_snapshot, current_state, last_state_change_at, created_at, submitted_at, resume_id, user_id)
                               VALUES (%s,%s,%s,'primary_candidate',%s,%s,'APPLIED',%s,%s,%s,%s,%s) RETURNING id""",
                            (job_id, attempt, prev_id, job["title"], job["company"], _now(), _now(), now, resume_id, user_id),
                        )
                    except Exception as e:
                        if "resume_id" in str(e).lower() or "column" in str(e).lower():
                            cur.execute(
                                """INSERT INTO applications (job_id, attempt_number, previous_application_id, candidate_id, job_title_snapshot, company_snapshot, current_state, last_state_change_at, created_at, submitted_at, user_id)
                                   VALUES (%s,%s,%s,'primary_candidate',%s,%s,'APPLIED',%s,%s,%s,%s) RETURNING id""",
                                (job_id, attempt, prev_id, job["title"], job["company"], _now(), _now(), now, user_id),
                            )
                        else:
                            raise
                    app_id = cur.fetchone()["id"]
                    cur.execute("INSERT INTO application_events (application_id, event_type, timestamp, actor) VALUES (%s,'application_recorded_externally',%s,'user')", (app_id, _now()))
                    cur.execute("INSERT INTO application_outcomes (application_id, outcome) VALUES (%s,'NONE') ON CONFLICT DO NOTHING", (app_id,))
            return self.get_application(app_id, user_id=user_id)  # type: ignore
        finally:
            conn.close()

    def set_outcome(self, app_id: int, outcome: str, reason: Optional[str] = None, user_id: Optional[int] = None) -> Dict[str, Any]:
        if outcome not in ALLOWED_OUTCOMES:
            raise ValueError(f"Invalid outcome: {outcome}")
        if outcome in ("OFFER", "NONE"):
            raise ValueError(f"{outcome} is not a valid closing outcome")
        conn = _conn()
        try:
            with conn:
                with conn.cursor(cursor_factory=RealDictCursor) as cur:
                    cur.execute(
                        "SELECT current_state FROM applications WHERE id = %s AND user_id IS NOT DISTINCT FROM %s FOR UPDATE",
                        (app_id, user_id),
                    )
                    row = cur.fetchone()
                    if not row:
                        raise ValueError("Application not found")
                    if row["current_state"] == "CLOSED":
                        raise ValueError("Application already closed")
                    # Allow APPLIED -> CLOSED via outcome, also PREPARING/READY_TO_APPLY -> CLOSED via WITHDRAWN/EXPIRED
                    cur.execute("SELECT outcome FROM application_outcomes WHERE application_id = %s", (app_id,))
                    existing = cur.fetchone()
                    if existing and existing["outcome"] != "NONE":
                        raise ValueError("Outcome already set")
                    cur.execute("INSERT INTO application_outcomes (application_id, outcome, decided_at, reason) VALUES (%s,%s,%s,%s) ON CONFLICT (application_id) DO UPDATE SET outcome = EXCLUDED.outcome, decided_at = EXCLUDED.decided_at, reason = EXCLUDED.reason", (app_id, outcome, _now(), reason))
                    cur.execute("UPDATE applications SET current_state='CLOSED', last_state_change_at=%s WHERE id=%s", (_now(), app_id))
                    cur.execute("INSERT INTO application_events (application_id, event_type, timestamp, actor, payload) VALUES (%s,'closed',%s,'user',%s)", (app_id, _now(), outcome))
            return self.get_application(app_id, user_id=user_id)  # type: ignore
        finally:
            conn.close()

    def add_event(self, app_id: int, event_type: str, actor: str = "user", payload: Optional[str] = None, user_id: Optional[int] = None) -> Dict[str, Any]:
        if event_type not in GENERIC_ALLOWED_EVENTS:
            raise ValueError(f"Invalid event_type for generic endpoint: {event_type}. Allowed: {GENERIC_ALLOWED_EVENTS}")
        if actor not in ("user", "system"):
            raise ValueError("Invalid actor")
        # Allow-list payload to prevent secrets
        if payload and len(payload) > 2000:
            raise ValueError("Payload too large")
        conn = _conn()
        try:
            with conn:
                with conn.cursor() as cur:
                    cur.execute(
                        "SELECT id FROM applications WHERE id = %s AND user_id IS NOT DISTINCT FROM %s FOR UPDATE",
                        (app_id, user_id),
                    )
                    if not cur.fetchone():
                        raise ValueError("Application not found")
                    cur.execute("INSERT INTO application_events (application_id, event_type, timestamp, actor, payload) VALUES (%s,%s,%s,%s,%s)", (app_id, event_type, _now(), actor, payload))
            timeline = self.get_timeline(app_id, user_id=user_id)
            return timeline[-1] if timeline else {}
        finally:
            conn.close()


def get_application_service() -> ApplicationService:
    return ApplicationService()
