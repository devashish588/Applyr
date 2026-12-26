"""The Copilot and the interview kit's company insights do no research, so a
company claim that isn't in the job post given to them must not be shown as fact."""
import core.services.copilot_service as copilot_mod
import core.services.interview_service as interview_mod
from core.services.copilot_service import COPILOT_SYSTEM_PROMPT, CopilotService
from core.services.grounding import quoted_claims, unsourced_specifics
from core.services.interview_service import InterviewService

JD = ("Acme Robotics builds warehouse picking robots. You will join the fleet software team in Pune. "
      "Stack: Python, ROS and Postgres. CTC: 18 LPA.")

KIT = {
    "behavioral_questions": [{"question": "Tell me about a hard bug", "category": "b", "star_guidance": "S/T/A/R"}],
    "technical_questions": [],
    "talking_points": [],
}


def _kit_with(monkeypatch, insights):
    monkeypatch.setattr(interview_mod, "chat_json", lambda **k: {**KIT, "company_insights": insights})


def test_insight_quoting_the_job_post_is_kept_and_an_invented_one_is_dropped(monkeypatch):
    _kit_with(monkeypatch, [
        {"claim": "Builds warehouse robots", "quote": "builds warehouse picking robots"},
        {"claim": "Raised a $200M Series D and has 5,000 staff", "quote": "raised a $200M Series D"},
    ])
    kit = InterviewService().generate_prep_kit("SWE", "Acme Robotics", JD)

    assert kit["company_insights_source"] == "job_post"
    assert kit["company_insights_quotes"] == [{"claim": "Builds warehouse robots", "quote": "builds warehouse picking robots"}]
    assert kit["company_insights_dropped"] == 1
    assert "warehouse robots" in kit["company_insights"]
    assert "Series D" not in kit["company_insights"] and "5,000" not in kit["company_insights"]


def test_free_text_insights_from_memory_are_not_shown(monkeypatch):
    _kit_with(monkeypatch, "Acme is a unicorn known for its flat culture and pays top of market.")
    kit = InterviewService().generate_prep_kit("SWE", "Acme Robotics", JD)

    assert kit["company_insights_source"] == "none"
    assert "unicorn" not in kit["company_insights"] and "top of market" not in kit["company_insights"]
    assert "couldn't be matched to the job post" in kit["company_insights"]


def test_without_a_job_post_no_company_claim_survives(monkeypatch):
    _kit_with(monkeypatch, [{"claim": "Uses Kubernetes on AWS", "quote": "we run Kubernetes on AWS"}])
    kit = InterviewService().generate_prep_kit("SWE", "Acme Robotics", "")

    assert kit["company_insights_quotes"] == []
    assert "Kubernetes" not in kit["company_insights"]
    assert "No job post on file" in kit["company_insights"]


def test_copilot_flags_pay_and_stack_not_in_the_job_post(monkeypatch):
    answer = ("ACME OFFER\n\nSummary: Acme pays $180k and runs Kubernetes.\n\nPoints:\n- The post lists Python\n"
              "- CTC is 18 LPA\n\nRecommended Actions:\n1. Ask about the team")
    monkeypatch.setattr(copilot_mod, "chat_json", lambda **k: {"message": answer, "suggestions": [], "action_type": "advice"})
    res = CopilotService().ask_copilot("What does Acme pay?", job_context={"title": "SWE", "company": "Acme Robotics", "jd_text": JD})

    assert res["grounding"] == "job_post"
    assert "$180k" in res["unsourced"] and "kubernetes" in res["unsourced"]
    # What the post does say, and list numbers, are not flagged.
    assert not {"python", "18 LPA", "1"} & set(res["unsourced"])


def test_copilot_without_a_job_is_marked_general_knowledge(monkeypatch):
    monkeypatch.setattr(copilot_mod, "chat_json", lambda **k: {"message": "Stripe has 8,000 employees.", "suggestions": []})
    res = CopilotService().ask_copilot("Tell me about Stripe")
    assert res["grounding"] == "general"
    assert res["unsourced"] == ["8,000"]


def test_copilot_prompt_no_longer_frames_answers_as_findings():
    assert "Key Findings" not in COPILOT_SYSTEM_PROMPT
    assert "no web access" in COPILOT_SYSTEM_PROMPT


def test_quote_check_needs_a_real_quote():
    kept, dropped = quoted_claims([{"claim": "x", "quote": "the"}, {"claim": "y"}], "the team")
    assert kept == [] and dropped == 2


def test_numbers_match_across_separators():
    assert unsourced_specifics("Pay is ₹12,00,000", ["CTC 1200000 per year"]) == []
    assert unsourced_specifics("Growth of 40%", ["growth"]) == ["40%"]
