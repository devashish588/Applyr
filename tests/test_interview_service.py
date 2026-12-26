import pytest
from core.services.interview_service import InterviewService

def test_heuristic_prep_kit():
    svc = InterviewService()
    kit = svc._heuristic_prep_kit("Backend Engineer", "Stripe", ["Python", "PostgreSQL"])
    assert len(kit["behavioral_questions"]) >= 1
    assert len(kit["technical_questions"]) >= 1
    assert "Stripe" in kit["company_insights"]

def test_evaluate_answer_short_fallback():
    svc = InterviewService()
    eval_res = svc.evaluate_answer("Tell me about yourself", "Short")
    assert eval_res["score"] == 30
    assert "brief" in eval_res["feedback"].lower()


def test_heuristic_prep_kit_is_labelled_and_invents_nothing():
    kit = InterviewService()._heuristic_prep_kit("Backend Engineer", "Stripe", [])
    assert kit["offline"] is True
    assert kit["talking_points"] == []  # no skills on file, so no claimed experience


def test_evaluate_answer_without_ai_gives_no_score(monkeypatch):
    import core.services.interview_service as mod

    def down(*a, **k):
        raise RuntimeError("All AI providers unavailable")

    monkeypatch.setattr(mod, "chat_json", down)
    answer = "I led the migration of our billing service to Postgres over three months."
    res = InterviewService().evaluate_answer("Tell me about a project", answer)
    assert res["score"] is None and res["offline"] is True
    assert res["strengths"] == [] and res["sample_improved_answer"] == ""
