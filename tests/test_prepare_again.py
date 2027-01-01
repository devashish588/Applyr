"""Prepare shows the same work on every visit, in words a person can use."""
import json
from unittest.mock import patch

import pytest

from core.services import application_writer as w
from core.services.match_service import get_match_service
from tests.test_user_isolation import as_user, world  # noqa: F401

ME = {"name": "Priya Sharma", "email": "p@example.com", "skills": ["Python", "React", "SQL"],
      "experience": [{"title": "ML Intern", "company": "Acme Labs", "duration": "Jun 2025", "bullets": ["Built a search service with Python"]}],
      "projects": [{"name": "TaskBoard", "bullets": ["Built a task app with React"]}], "education": [{"degree": "B.Tech", "institution": "COEP", "duration": "2022-2026"}]}


def test_opening_it_again_shows_what_was_built(world, as_user):  # noqa: F811
    world.resume(world.alice)
    c, url = as_user(world.alice), f"/api/applications/studio/{world.job}"
    assert c.get(url).status_code == 404
    first = c.post(url, json={}).get_json()["studio"]
    again = c.get(url).get_json()["studio"]
    assert again["job"]["title"] == first["job"]["title"] == "Python Developer"
    assert again["cover_letter"] == first["cover_letter"] and again["tailored_resume"]["preview"] == first["tailored_resume"]["preview"]
    assert as_user(world.bob).get(url).status_code == 404


def test_a_letter_changed_in_the_chat_is_the_one_shown(world, as_user):  # noqa: F811
    world.resume(world.alice)
    c, url = as_user(world.alice), f"/api/applications/studio/{world.job}"
    c.post(url, json={})

    class Gateway:
        def generate(self, _request):
            return type("R", (), {"text": "A shorter letter."})
    with patch("core.ai.gateway.get_ai_gateway", return_value=Gateway()):
        assert c.post(f"{url}/chat", json={"message": "shorter"}).status_code == 200
    assert c.get(url).get_json()["studio"]["cover_letter"]["text"] == "A shorter letter."


def test_the_resume_reads_as_a_resume():
    text = w.resume_text(ME, ["React"])
    assert "{" not in text and text.startswith("Priya Sharma\np@example.com")
    assert "SKILLS\nReact, Python, SQL" in text and "ML Intern, Acme Labs (Jun 2025)\n- Built a search service with Python" in text


def test_a_plain_letter_says_only_what_the_resume_says():
    text = w.plain_letter(ME, "AI Engineer", "Globex", "We use Python, Java and AWS")
    assert "Your post asks for Python, which I have worked with." in text
    assert "Java" not in text and "AWS" not in text and "..." not in text and text.endswith("Priya Sharma")


def test_an_ai_letter_is_used_only_when_the_resume_backs_it():
    with patch.object(w, "_ask", return_value="Dear team, I built a search service with Python."):
        assert w.letter(ME, "AI Engineer", "Globex", "")[1] == w.MADE_BY_AI
    for bad in ("I led 40 engineers.", "I know Kubernetes.", "Dear [Hiring Manager], I use Python."):
        with patch.object(w, "_ask", return_value=bad):
            text, by = w.letter(ME, "AI Engineer", "Globex", "")
            assert by == w.REJECTED and bad not in text


def test_a_job_that_lists_no_skills_claims_no_match():
    a = get_match_service().analyze(job_id=1, job_title="AI & Datascience Faculty", job_location="Pune", jd_text="Teach our students.", required_skills=[])
    assert json.loads(get_match_service().to_json(a))["skill_match"]["matched"] == []
    assert "0 required skills" not in a.explanation


def test_best_jobs_are_ranked_by_the_score_shown():
    from core.services.today_service import build_shortlist
    item = lambda i, fit, base, tier="HOT": {"job": {"id": i, "title": f"J{i}", "fit_score": fit}, "baseline_analysis": {"final_score": base}, "priority": {"tier": tier}}
    out = build_shortlist([item(1, 20, 90), item(2, None, 55), item(3, 82, 60), item(4, 84, 60, "REVIEW"), item(5, 60, 99)], set())["shortlist"]
    assert [(x["job"]["id"], x["fit_score"]) for x in out] == [(3, 82), (4, 84), (5, 60), (2, 55)]  # 1 was scored 20 by its run
    assert len(build_shortlist([item(1, 20, 90)], set())["shortlist"]) == 1  # the best there is, when nothing is better


@pytest.mark.parametrize("text, skills", [
    ("Asha Rao\nasha@example.com\nSkills: Python, SQL, React\nEducation\nB.Tech, COEP 2026\n", ["Python", "SQL", "React"]),
    ("Asha Rao\nasha@example.com\n\nSKILLS\nLanguages: Python, SQL\nTools: Git\n", ["Python", "SQL", "Git"])])
def test_skills_on_one_line_are_read(tmp_path, text, skills):
    from core.services.resume_layout import parse_file
    f = tmp_path / "cv.txt"
    f.write_text(text)
    assert parse_file(str(f))["skills"] == skills


def test_a_recipe_is_not_a_resume(world, as_user):  # noqa: F811
    import io
    for text, says in (("Banana Bread\n\nMash the bananas. Python-like swirl.\nBake for 50 minutes.", "doesn't look like a resume"),):
        r = as_user(world.alice).post("/api/upload-resume", data={"file": (io.BytesIO(text.encode()), "cv.txt")}, content_type="multipart/form-data")
        assert r.status_code == 400 and says in r.get_json()["error"]
