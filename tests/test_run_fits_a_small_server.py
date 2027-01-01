"""A run started on the website works inside a 512 MB server. Reading all 500+ company boards
needed 700 MB, so the host killed it and the run "stopped because the server restarted"."""
from pathlib import Path
from types import SimpleNamespace

from pipeline import orchestrator as o

board = lambda i, jobs=0, read="": SimpleNamespace(id=f"b{i}", source_type="ats", last_job_count=jobs, last_run_at=read)
site = SimpleNamespace(id="hirastra", source_type="hirastra")


def test_the_most_useful_boards_are_read_first_then_the_longest_unread():
    boards = [board(1), board(2, 5, "2027-01-02"), board(3, 9, "2027-01-02"), board(4, 0, "2027-01-02"), board(5, 0, "2026-12-01")]
    got = o._choose_boards([site, *boards], 4)
    assert [s.id for s in got] == ["hirastra", "b1", "b2", "b3", "b5"]  # every other kind of source stays, in order


def test_without_a_limit_every_board_is_read():
    boards = [board(i) for i in range(5)]
    assert o._choose_boards(boards, 0) == boards and o._choose_boards(boards, 9) == boards


def test_reading_boards_reports_progress_and_keeps_every_result(monkeypatch):
    monkeypatch.setattr("core.services.job_source_adapters.dispatch_with_policy", lambda src, *a: src.id)
    seen = []
    got = o._prefetch_boards([board(i) for i in range(60)], {}, None, lambda n, total: seen.append((n, total)))
    assert len(got) == 60 and got["b7"][0] == "b7" and seen == [(50, 60), (60, 60)]


def test_the_web_server_is_set_to_fit_512_mb():
    docker = (Path(__file__).parent.parent / "Dockerfile.backend").read_text()
    for setting in ("MALLOC_ARENA_MAX=2", "DISCOVERY_BOARD_WORKERS=3", "DISCOVERY_BOARDS_PER_RUN=150"):
        assert setting in docker
    assert o.BOARDS_PER_RUN == 0  # the scheduled runs, which set none of these, read every board
