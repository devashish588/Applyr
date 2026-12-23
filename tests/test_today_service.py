"""Today's shortlist (PRD phase 3, R9): pure logic, no database or AI."""
from datetime import datetime, timezone

from core.services.today_service import build_shortlist, why_it_fits

NOW = datetime(2026, 12, 22, 9, 0, tzinfo=timezone.utc)


def _item(jid, **job):
    job.setdefault("title", f"Engineer {jid}")
    job.setdefault("scraped_at", "2026-12-01T10:00:00")
    return {"job": {"id": jid, **job},
            "baseline_analysis": {"final_score": 70,
                                  "matched_requirements": ["Skill: Python", "Skill: SQL", "Role: matches X"],
                                  "missing_requirements": ["Skill: Docker"]},
            "priority": {"tier": "WARM"}}


def test_why_lines_cover_skills_years_place_and_date():
    job = {"location": "Bengaluru, India", "posted_at": "2026-12-20T08:00:00", "exp_min_years": 0}
    lines = why_it_fits(job, _item(1)["baseline_analysis"], NOW)
    assert lines == ["Matches your skills: Python, SQL", "Asks for what your resume lacks: Docker",
                     "No years of experience asked", "Where: Bengaluru, India", "Posted 2 days ago"]
    undated = why_it_fits({"jd_text": "Need 2+ years of Python", "scraped_at": "2026-12-22T07:00:00"}, {}, NOW)
    assert undated == ["Asks for 2+ years", "First seen today, posting date unknown"]


def test_shortlist_keeps_rank_skips_applied_and_caps_size():
    ranked = [_item(i, scraped_at="2026-12-22T01:00:00" if i < 3 else "2026-12-01T10:00:00") for i in range(1, 30)]
    out = build_shortlist(ranked, applied_job_ids={2}, now=NOW, size=50)
    ids = [p["job"]["id"] for p in out["shortlist"]]
    assert ids[:3] == [1, 3, 4] and len(ids) == 20          # rank order, applied job 2 left out, max 20
    assert out["eligible"] == 28 and out["new_today"] == 1   # only job 1 is new and not applied
    assert out["shortlist"][0]["is_new"] and out["shortlist"][0]["fit_score"] == 70


def test_matched_skills_come_from_the_job_text():
    job = {"title": "Backend Engineer", "jd_text": "We use Python, Node.js and C++. R&D team. Postgres.",
           "location": "Pune, India", "scraped_at": "2026-12-22T07:00:00"}
    lines = why_it_fits(job, {}, NOW, resume_skills=["Python", "R", "Java", "Node.js", "C++", "SQL"])
    assert lines[0] == "Matches your skills: Python, Node.js, C++"   # no R (only R&D), no Java, no SQL
    nothing = why_it_fits({"title": "Engineer", "jd_text": "Great team."}, {}, NOW, resume_skills=["Python"])
    assert not any(l.startswith("Matches") for l in nothing)


def test_week_numbers():
    from datetime import datetime, timezone
    from core.services.today_service import week_numbers
    now = datetime(2026, 12, 22, 12, tzinfo=timezone.utc)
    apps = [{"submitted_at": "2026-12-20T10:00:00"}, {"submitted_at": "2026-12-01T10:00:00"}, {"submitted_at": None}]
    mails = [{"sent_at": "2026-12-15T09:00:00+00:00", "state": "replied"},
             {"sent_at": "2026-12-18T09:00:00+00:00", "state": "sent"},
             {"sent_at": "2026-12-19T09:00:00+00:00", "state": "sent"},
             {"sent_at": "2026-10-01T09:00:00+00:00", "state": "replied"},   # older than 30 days
             {"sent_at": None, "state": "draft"}]
    assert week_numbers(apps, mails, now) == {"applied_total": 2, "applied_this_week": 1, "emails_sent_30d": 3,
                                               "replies_30d": 1, "reply_rate": 33}
    assert week_numbers([], [], now)["reply_rate"] is None
