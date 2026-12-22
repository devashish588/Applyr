"""Applications board (PRD phase 3): five columns over the lifecycle states.

The step planner is pure; one test walks a real application across the board
on the isolated TEST database.
"""
import uuid

import pytest

from core.services.application_service import board_column, board_steps
from tests.conftest import require_isolated_test_db
from tests.test_job_hide import _exec, _one


def test_columns_cover_every_state():
    assert [board_column(s) for s in ("DISCOVERED", "PREPARING", "READY_TO_APPLY")] == ["saved"] * 3
    assert [board_column(s) for s in ("APPLIED", "SCREENING", "INTERVIEW", "FINAL", "OFFER", "CLOSED")] == [
        "applied", "applied", "interview", "interview", "offer", "closed"]


def test_steps_follow_the_lifecycle_forward_only():
    assert board_steps("PREPARING", "saved") == []
    assert board_steps("DISCOVERED", "applied") == [("state", "PREPARING"), ("apply",)]
    assert board_steps("READY_TO_APPLY", "offer") == [("apply",), ("state", "INTERVIEW"), ("state", "OFFER")]
    assert board_steps("SCREENING", "interview") == [("state", "INTERVIEW")]
    assert board_steps("FINAL", "offer") == [("state", "OFFER")]
    assert board_steps("APPLIED", "closed", "REJECTED") == [("outcome", "REJECTED")]
    with pytest.raises(ValueError, match="forward"):
        board_steps("INTERVIEW", "applied")
    with pytest.raises(ValueError, match="how it ended"):
        board_steps("APPLIED", "closed")
    with pytest.raises(ValueError, match="reopened"):
        board_steps("CLOSED", "saved")


def test_move_walks_a_real_application_across_the_board():
    client = require_isolated_test_db()
    from core.services.application_service import get_application_service
    svc = get_application_service()
    m = f"board-{uuid.uuid4().hex[:8]}"
    _exec(client, "INSERT INTO jobs (title, company, location, type, url, jd_text, source) VALUES (%s,%s,%s,%s,%s,%s,%s)",
          ("Backend Engineer", f"BoardCo {m}", "Remote", "fulltime", f"https://board.io/{m}", "role", "test"))
    job_id = _one(client, "SELECT id FROM jobs WHERE url=%s", (f"https://board.io/{m}",))[0]
    try:
        app = svc.create_application(job_id=job_id)
        assert board_column(app["current_state"]) == "saved"
        assert svc.move_to_column(app["id"], "interview")["current_state"] == "INTERVIEW"
        assert svc.get_application(app["id"])["submitted_at"] is not None     # applying set the date
        with pytest.raises(ValueError):
            svc.move_to_column(app["id"], "applied")
        assert svc.move_to_column(app["id"], "closed", outcome="REJECTED", reason="test")["current_state"] == "CLOSED"
        cards = [c for c in svc.board()["columns"]["closed"] if c["id"] == app["id"]]
        assert cards and cards[0]["outcome"] == "REJECTED"
    finally:
        for sql in ("DELETE FROM application_events WHERE application_id IN (SELECT id FROM applications WHERE job_id=%s)",
                    "DELETE FROM application_outcomes WHERE application_id IN (SELECT id FROM applications WHERE job_id=%s)",
                    "DELETE FROM applications WHERE job_id=%s", "DELETE FROM jobs WHERE id=%s"):
            _exec(client, sql, (job_id,))
