"""ATS board auto-discovery (PRD phase 2, R5). No network: fetch is faked."""
import json

from core.services.board_discovery import discover, probe, slugs


def test_slug_spellings():
    assert slugs("Tata 1mg") == ["tata1mg", "tata-1mg", "tata"]
    assert slugs("Acme Technologies Pvt Ltd") == ["acme"]
    assert slugs("Sarvam AI") == ["sarvamai", "sarvam-ai", "sarvam"]


def _fetch(boards):
    def fetch(url):
        for key, payload in boards.items():
            if key in url:
                return 200, json.dumps(payload), None
        return 404, "", "HTTP_ERROR"
    return fetch


def test_probe_finds_live_board_and_counts_fitting_jobs():
    fetch = _fetch({"api.lever.co/v0/postings/acme?": [
        {"text": "Software Engineer", "categories": {"location": "Bengaluru"}},
        {"text": "Account Executive", "categories": {"location": "Bengaluru"}}]})
    b = probe("Acme", fetch, lambda p: "Engineer" in p["title"])
    assert (b.ats, b.slug, b.url, b.jobs, b.fitting) == ("lever", "acme", "https://jobs.lever.co/acme", 2, 1)


def test_empty_or_missing_boards_are_skipped_and_duplicates_merged():
    fetch = _fetch({"boards/emptyco/jobs": {"jobs": []},
                    "job-board/acme": {"jobs": [{"title": "Backend Engineer", "location": "Remote", "isRemote": True}]}})
    assert probe("Emptyco", fetch, lambda p: True) is None
    boards = discover(["Acme", "ACME", "Nobody"], fetch, lambda p: True, workers=2)
    assert [b.url for b in boards] == ["https://jobs.ashbyhq.com/acme"]
