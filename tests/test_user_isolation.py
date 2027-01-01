"""Two signed-in accounts must never see or change each other's personal data.

The job library is shared on purpose. Resume, profile and preferences, drafts,
documents, interviews, follow-ups and application status are personal.
Every test signs in as real users against the isolated test database.
"""
import json
import os
import uuid
from pathlib import Path
from unittest.mock import patch

import pytest

import db.db_client as dbc
from core.ai import keys as ai_keys
from tests.conftest import require_isolated_test_db

ROOT = Path(__file__).resolve().parent.parent
ALICE_RESUME = {"name": "Alice Example", "email": "alice@example.test", "skills": ["AliceSkill", "Python"],
                "roles": ["Alice Engineer"], "experience": [{"title": "Dev", "company": "Acme"}],
                "projects": [{"name": "P"}], "education": [{"degree": "BSc"}], "confidence": 95}
LEGACY_RESUME = {**ALICE_RESUME, "name": "Legacy Owner", "email": "legacy@example.test", "skills": ["LegacySkill"]}


class World:
    """Two accounts, one shared job, and helpers to act as either account."""

    def __init__(self, db):
        self.db = db
        self.tag = uuid.uuid4().hex[:10]
        self.alice = self._user("alice")
        self.bob = self._user("bob")
        self.job = self.new_job()

    def sql(self, query, params=(), fetch=False):
        conn = self.db._conn()
        try:
            with conn.cursor() as cur:
                cur.execute(query, params)
                rows = cur.fetchall() if fetch else None
            conn.commit()
            return rows
        except Exception:
            conn.rollback()
            raise
        finally:
            self.db._put_conn(conn)

    def _user(self, name):
        return self.sql("INSERT INTO users (google_sub, email, name) VALUES (%s,%s,%s) RETURNING id",
                        (f"{name}-{self.tag}", f"{name}-{self.tag}@example.test", name.title()), fetch=True)[0][0]

    def new_job(self, **extra):
        cols = {"title": "Python Developer", "company": f"Co{self.tag}", "source": "test", "status": "found",
                "url": f"https://jobs.example.test/{uuid.uuid4().hex}", "jd_text": "We need Python and AliceSkill.",
                "hr_email": "hr@example.test", "location": "Remote",
                "scraped_at": "2026-12-30T00:00:00+00:00", "last_seen_at": "2026-12-30T00:00:00+00:00", **extra}
        names = ", ".join(cols)
        return self.sql(f"INSERT INTO jobs ({names}) VALUES ({', '.join(['%s'] * len(cols))}) RETURNING id",
                        tuple(cols.values()), fetch=True)[0][0]

    def resume(self, user_id, parsed=None):
        parsed = parsed or ALICE_RESUME
        return self.sql(
            "INSERT INTO resumes (filename, stored_path, file_size, mime_type, status, active, uploaded_at, parsed_at, "
            "parsed_json, skills_json, roles_json, user_id) VALUES (%s,%s,10,'text/plain','READY',TRUE,%s,%s,%s,%s,%s,%s) RETURNING id",
            ("mine.txt", f"/gone/{uuid.uuid4().hex}.txt", "2026-12-30T00:00:00+00:00", "2026-12-30T00:00:00+00:00",
             json.dumps(parsed), json.dumps(parsed["skills"]), json.dumps(parsed["roles"]), user_id), fetch=True)[0][0]

    def draft(self, user_id, job_id=None, **extra):
        d = {"email_subject": "Alice subject", "email_body": "Alice private body", "status": "draft", **extra}
        with ai_keys.acting_as(user_id):
            self.db.save_job_draft(job_id or self.job, user_id, **d)

    def application(self, user_id, state="APPLIED"):
        return self.sql(
            "INSERT INTO applications (job_id, attempt_number, candidate_id, job_title_snapshot, company_snapshot, "
            "current_state, last_state_change_at, created_at, user_id) VALUES (%s,1,'primary_candidate','T','C',%s,%s,%s,%s) RETURNING id",
            (self.job, state, "2026-12-30T00:00:00+00:00", "2026-12-30T00:00:00+00:00", user_id), fetch=True)[0][0]

    def cleanup(self):
        self.sql("DELETE FROM resume_data WHERE filename = %s", (f"legacy-{self.tag}",))
        self.sql("DELETE FROM users WHERE id IN (%s,%s)", (self.alice, self.bob))
        self.sql("DELETE FROM jobs WHERE company = %s", (f"Co{self.tag}",))


@pytest.fixture
def world(monkeypatch):
    client = require_isolated_test_db()
    monkeypatch.setattr(dbc, "_db_instance", client)
    ai_keys.clear_cache()
    client._cache_clear()
    client._disk_invalidate()
    w = World(client)
    # Other tests re-run migration 011 alone, which brings back its "one active
    # resume in the whole app" index; 022 replaces it with one per account.
    w.sql((ROOT / "db/migrations/022_users.sql").read_text(encoding="utf-8"))
    yield w
    w.cleanup()
    ai_keys.clear_cache()
    client._cache_clear()
    client._disk_invalidate()


@pytest.fixture
def as_user(world):
    """as_user(user_id) -> a test client signed in as that account."""
    import ui.app as webapp
    webapp.limiter.enabled = False
    webapp._TODAY_CACHE.clear()

    def sign_in(user_id):
        c = webapp.app.test_client()
        with c.session_transaction() as s:
            s["user_id"] = user_id
        return c

    yield sign_in
    webapp._TODAY_CACHE.clear()


@pytest.fixture
def legacy_resume(world):
    """The single global resume_data row left over from before accounts existed."""
    world.sql(
        "INSERT INTO resume_data (filename, file_size, uploaded_at, parsed_at, parse_status, parsed_json, skills_json, roles_json, health_json) "
        "VALUES (%s,1,'2026-01-01','2026-01-01','success',%s,%s,%s,%s)",
        (f"legacy-{world.tag}", json.dumps(LEGACY_RESUME), json.dumps(LEGACY_RESUME["skills"]),
         json.dumps(LEGACY_RESUME["roles"]), json.dumps({"resume_parsed": True})))
    world.db._cache_clear()
    world.db._disk_invalidate()


# ── 1.1 Resume ────────────────────────────────────────────────────────────────

RESUME_URLS = ["/api/resume-status", "/api/resume/parsed", "/api/resume/skills", "/api/resume/roles",
               "/api/resume/experience", "/api/resume/education", "/api/resume/health", "/api/status",
               "/api/setup/status", "/api/candidate/intelligence"]


@pytest.mark.parametrize("url", RESUME_URLS)
def test_account_without_resume_never_gets_someone_elses(world, as_user, legacy_resume, url):
    world.resume(world.alice)
    text = as_user(world.bob).get(url).get_data(as_text=True)
    for secret in ("Alice", "alice@", "Legacy", "legacy@"):
        assert secret not in text


def test_account_without_resume_is_told_it_has_none(world, as_user, legacy_resume):
    world.resume(world.alice)
    bob = as_user(world.bob)
    assert bob.get("/api/resume-status").get_json() == {"uploaded": False, "parsed": False}
    assert bob.get("/api/resume/parsed").status_code == 404
    status = bob.get("/api/status").get_json()
    assert (status["resume_uploaded"], status["resume_parsed"], status["resume_path"]) == (False, False, None)


def test_account_sees_its_own_resume(world, as_user):
    world.resume(world.alice)
    alice = as_user(world.alice)
    st = alice.get("/api/resume-status").get_json()
    assert st["uploaded"] is True and st["parsed"]["name"] == "Alice Example" and st["filename"] == "mine.txt"
    assert alice.get("/api/resume/skills").get_json()["skills"] == ["AliceSkill", "Python"]
    assert alice.get("/api/status").get_json()["resume_uploaded"] is True


def test_services_that_name_no_user_read_the_acting_users_resume(world, legacy_resume):
    from core.services.master_resume_service import get_master_resume_service
    world.resume(world.alice)
    with ai_keys.acting_as(world.alice):
        assert get_master_resume_service().get_active()["parsed_json"]["name"] == "Alice Example"
        assert world.db.get_resume_data()["parsed_json"]["name"] == "Alice Example"
    with ai_keys.acting_as(world.bob):
        assert get_master_resume_service().get_active() is None
        assert world.db.get_resume_data() is None


def test_only_account_still_gets_the_resume_from_before_sign_in(world, legacy_resume, monkeypatch):
    from core.services.master_resume_service import get_master_resume_service
    monkeypatch.setattr(ai_keys, "single_user_id", lambda: world.bob)
    with ai_keys.acting_as(world.bob):
        assert get_master_resume_service().get_active()["parsed_json"]["name"] == "Legacy Owner"


def test_match_results_from_one_resume_are_not_shown_to_another_account(world, as_user):
    world.resume(world.alice)
    a = as_user(world.alice).get(f"/api/jobs/{world.job}").get_data(as_text=True)
    b = as_user(world.bob).get(f"/api/jobs/{world.job}").get_json()
    assert "AliceSkill" in a
    assert "AliceSkill" not in json.dumps(b["match"])
    assert "AliceSkill" not in (b["job"].get("match_details_json") or "")


def test_studio_uses_only_the_accounts_own_resume(world, legacy_resume):
    from core.services.studio_service import get_studio_service
    with ai_keys.acting_as(world.bob):
        ctx = get_studio_service().build(world.job, user_id=world.bob)
    text = json.dumps(ctx, default=str)
    assert "LegacySkill" not in text and "Legacy Owner" not in text
    assert ctx["resume_source"]["status"] == "NOT_FOUND"


# ── 1.2 Profile and preferences ───────────────────────────────────────────────

@pytest.fixture
def old_profile(tmp_path, monkeypatch):
    """A profile.json saved on this install before accounts existed."""
    path = tmp_path / "profile.json"
    path.write_text(json.dumps({"personal": {"name": "Old Owner", "email": "old@example.test", "phone": "5550001"},
                                "job_preferences": {"target_roles": ["Old Role"]}}), encoding="utf-8")
    monkeypatch.setenv("PROFILE_PATH", str(path))
    return path


def test_profiles_are_separate_and_never_touch_the_shared_file(world, as_user, old_profile):
    before = old_profile.read_bytes()
    alice, bob = as_user(world.alice), as_user(world.bob)
    r = alice.put("/api/profile", json={"target_roles": ["Alice Role"], "personal": {"phone": "111", "city": "Pune"}})
    assert r.status_code == 200
    bob.put("/api/profile", json={"target_roles": ["Bob Role"]})
    a, b = alice.get("/api/profile").get_json()["profile"], bob.get("/api/profile").get_json()["profile"]
    assert a["job_preferences"]["target_roles"] == ["Alice Role"] and a["personal"]["phone"] == "111"
    assert b["job_preferences"]["target_roles"] == ["Bob Role"] and "phone" not in b["personal"]
    assert old_profile.read_bytes() == before


def test_new_account_starts_with_only_its_own_name_and_email(world, as_user, old_profile):
    owner = json.loads(old_profile.read_text(encoding="utf-8"))["personal"]
    p = as_user(world.bob).get("/api/profile").get_json()["profile"]
    assert p["personal"] == {"name": "Bob", "email": f"bob-{world.tag}@example.test"}
    assert owner["name"] not in json.dumps(p) and owner["phone"] not in json.dumps(p)


def test_only_account_keeps_the_profile_from_before_sign_in(world, monkeypatch, old_profile):
    from core.services import profile_store
    owner = json.loads(old_profile.read_text(encoding="utf-8"))
    monkeypatch.setattr(ai_keys, "single_user_id", lambda: world.bob)
    assert profile_store.load(world.bob) == owner
    monkeypatch.setattr(ai_keys, "single_user_id", lambda: None)  # a second person joins later
    assert profile_store.load(world.bob) == owner
    assert profile_store.load(world.alice)["personal"]["name"] == "Alice"


def test_inferred_roles_do_not_carry_over_between_accounts(world, as_user):
    import io
    from unittest.mock import MagicMock
    parsed = MagicMock(); parsed.model_dump.return_value = {**ALICE_RESUME, "skills": ["Terraform", "Jenkins"]}
    with patch("agents.resume_parser_agent.ResumeParserAgent") as agent:
        agent.return_value.parse_file.return_value = parsed
        r = as_user(world.alice).post("/api/resume", data={"file": (io.BytesIO(b"x"), "a.txt")})
    assert r.status_code == 200
    assert "DevOps Engineer" in as_user(world.alice).get("/api/profile").get_json()["profile"]["inferred_roles"]
    assert as_user(world.bob).get("/api/profile").get_json()["profile"]["inferred_roles"] == []
    assert "Terraform" not in as_user(world.bob).get("/api/search-strategy").get_data(as_text=True)


def _orchestrator(user_id):
    from pipeline.orchestrator import Orchestrator
    with patch("pipeline.orchestrator.JobApplicationAgent") as job_agent, \
            patch("pipeline.orchestrator.EmailDraftingAgent"), patch("pipeline.orchestrator.RecruiterDiscoveryAgent"):
        job_agent.return_value.tailored_dir = "./resume/tailored/"
        job_agent.return_value.cover_letter_dir = "./resume/cover_letters/"
        with ai_keys.acting_as(user_id):
            return Orchestrator(run_id=f"iso-{uuid.uuid4().hex[:6]}")


def test_a_run_uses_the_profile_and_resume_of_whoever_started_it(world, as_user):
    world.resume(world.alice)  # its stored file is gone, as after a server restart
    as_user(world.alice).put("/api/profile", json={"target_roles": ["Alice Role"]})
    run = _orchestrator(world.alice)
    assert run.profile["job_preferences"]["target_roles"] == ["Alice Role"]
    assert run.resume_blocked is False and run.parsed_resume.name == "Alice Example"
    assert _orchestrator(world.bob).resume_blocked is True


def test_scheduled_run_acts_as_the_owner(world, monkeypatch):
    from core.services import scheduler_service
    seen = []

    class FakeRun:
        def __init__(self, **_kwargs):
            pass

        def run_full_pipeline(self, triggered_by):
            seen.append(ai_keys.current_user())
            return {}

    svc = scheduler_service.get_scheduler_service()
    monkeypatch.setattr(svc, "_update_run_record", lambda *a, **k: None)
    with patch("pipeline.orchestrator.Orchestrator", FakeRun):
        monkeypatch.setattr(ai_keys, "single_user_id", lambda: world.alice)
        svc._execute_manual_run("r1", "cron")
        monkeypatch.setattr(ai_keys, "single_user_id", lambda: None)
        monkeypatch.setattr(ai_keys, "owner_user_id", lambda: world.alice)  # several accounts: the oldest with a resume
        svc._execute_manual_run("r2", "cron")
        with ai_keys.acting_as(world.bob):
            svc._execute_manual_run("r3", "manual")
    assert seen == [world.alice, world.alice, world.bob]


# ── 1.3 Drafts ────────────────────────────────────────────────────────────────

def test_drafts_are_listed_only_for_their_owner(world, as_user):
    world.draft(world.alice)
    mine = as_user(world.alice).get("/api/emails").get_json()["emails"]
    assert [(e["id"], e["email_body"]) for e in mine] == [(world.job, "Alice private body")]
    assert as_user(world.bob).get("/api/emails").get_json()["emails"] == []


def test_draft_text_is_not_on_the_job_for_other_accounts(world, as_user):
    old = world.new_job(status="draft", email_body="Old shared body", email_subject="Old", tailored_resume_path="./resume/x.txt")
    world.draft(world.alice)
    a = as_user(world.alice).get(f"/api/jobs/{world.job}").get_json()["job"]
    assert a["email_body"] == "Alice private body" and a["status"] == "draft"
    bob = as_user(world.bob)
    for url in (f"/api/jobs/{world.job}", f"/api/jobs/{old}", f"/api/jobs?q=Co{world.tag}&show_hidden=1"):
        text = bob.get(url).get_data(as_text=True)
        assert "Python Developer" in text
        assert "private body" not in text and "Old shared body" not in text and "./resume/x.txt" not in text


def _send(client, items):
    with patch("email_module.sender.EmailSender") as S:
        S.return_value.configured = True
        S.return_value.send.return_value = True
        monkey = patch("core.services.master_resume_service.MasterResumeService.active_file", return_value=("resume.pdf", b"%PDF-1"))
        monkey.start()
        try:
            return client.post("/api/emails/send", json={"items": items}).get_json(), S.return_value.send
        finally:
            monkey.stop()


def test_another_accounts_draft_cannot_be_sent(world, as_user):
    world.draft(world.alice)
    out, send = _send(as_user(world.bob), [{"id": world.job}])
    assert out["sent"] == 0 and not send.called


def test_sending_marks_the_draft_sent_for_its_owner_only(world, as_user):
    world.draft(world.alice)
    world.draft(world.bob, email_body="Bob body")
    out, send = _send(as_user(world.alice), [{"id": world.job}])
    assert out["sent"] == 1 and send.call_args.kwargs["body"] == "Alice private body"
    assert send.call_args.kwargs["files"] == [("resume.pdf", b"%PDF-1")]  # the text says a resume is attached
    assert as_user(world.alice).get("/api/emails").get_json()["emails"] == []
    assert [e["email_body"] for e in as_user(world.bob).get("/api/emails").get_json()["emails"]] == ["Bob body"]
    assert as_user(world.alice).get(f"/api/jobs/{world.job}").get_json()["job"]["status"] == "sent"
    assert world.sql("SELECT status FROM jobs WHERE id=%s", (world.job,), fetch=True) == [("found",)]


def test_a_run_saves_its_draft_for_whoever_started_it(world):
    world.resume(world.alice)
    run = _orchestrator(world.alice)
    url = world.sql("SELECT url FROM jobs WHERE id=%s", (world.job,), fetch=True)[0][0]
    with ai_keys.acting_as(world.alice):
        run._save_to_db({"url": url, "title": "Python Developer"},
                        {"fit_score": 81, "tailored_resume_path": "./resume/t.txt", "cover_letter_path": "./resume/c.txt"},
                        {"to": "hr@example.test", "subject": "S", "body": "Drafted for Alice"}, status="draft")
        assert [d["email_body"] for d in world.db.get_unsent_emails()] == ["Drafted for Alice"]
    shared = world.sql("SELECT fit_score, status, email_subject, email_body, tailored_resume_path, cover_letter_path "
                       "FROM jobs WHERE id=%s", (world.job,), fetch=True)[0]
    assert shared == (None, "found", None, None, None, None)  # the score is Alice's too
    with ai_keys.acting_as(world.alice):
        assert world.db.get_job_by_id(world.job)["fit_score"] == 81
    with ai_keys.acting_as(world.bob):
        assert world.db.get_job_by_id(world.job)["fit_score"] is None


def test_each_accounts_documents_are_written_to_its_own_folder(world):
    world.resume(world.alice); world.resume(world.bob)
    a, b = _orchestrator(world.alice).job_agent, _orchestrator(world.bob).job_agent
    assert a.tailored_dir != b.tailored_dir and a.cover_letter_dir != b.cover_letter_dir


def test_without_accounts_drafts_stay_on_the_job_row(world):
    old = world.new_job(status="draft", email_body="Local body", email_subject="Local")
    assert any(d["id"] == old and d["email_body"] == "Local body" for d in world.db.get_unsent_emails())
    assert world.db.get_job_by_id(old)["email_body"] == "Local body"


def test_dashboard_counts_only_the_accounts_own_emails(world, as_user):
    world.draft(world.alice, status="sent")
    sent = lambda uid: as_user(uid).get("/api/analytics").get_json()["analytics"]["emails_sent"]
    assert (sent(world.alice), sent(world.bob)) == (1, 0)


def test_a_company_already_contacted_is_remembered_per_account(world):
    world.draft(world.alice, status="sent")
    for uid, contacted in ((world.alice, True), (world.bob, False)):
        with ai_keys.acting_as(uid):
            assert world.db.email_exists_for_company(f"co{world.tag}") is contacted


# ── 1.4 Documents ─────────────────────────────────────────────────────────────

def test_documents_download_only_for_their_owner(world, as_user):
    f = ROOT / "resume" / f"iso-{world.tag}.txt"
    f.write_text("alice document", encoding="utf-8")
    try:
        world.draft(world.alice, tailored_resume_path=str(f), cover_letter_path=str(f))
        shared = world.new_job(tailored_resume_path=str(f), cover_letter_path=str(f))
        for kind in ("resume", "cover"):
            r = as_user(world.alice).get(f"/api/jobs/{world.job}/asset/{kind}")
            assert r.status_code == 200 and r.data == b"alice document"
            r.close()
            assert as_user(world.bob).get(f"/api/jobs/{world.job}/asset/{kind}").status_code == 404
            assert as_user(world.bob).get(f"/api/jobs/{shared}/asset/{kind}").status_code == 404
    finally:
        f.unlink()


# ── 1.5 Interviews, follow-ups and feedback ───────────────────────────────────

def test_interviews_belong_to_the_applications_owner(world, as_user):
    app_id = world.application(world.alice)
    alice, bob = as_user(world.alice), as_user(world.bob)
    base = f"/api/applications/{app_id}/interviews"
    made = alice.post(base, json={"stage": "TECHNICAL", "notes": "private"})
    assert made.status_code == 201
    iid = made.get_json()["interview"]["id"]
    assert bob.get(base).status_code == 404
    assert bob.post(base, json={"stage": "FINAL"}).status_code == 404
    assert bob.post(f"/api/interviews/{iid}/complete", json={"notes": "x"}).status_code == 404
    assert bob.post(f"/api/interviews/{iid}/cancel").status_code == 404
    rows = alice.get(base).get_json()["interviews"]
    assert [(r["status"], r["notes"]) for r in rows] == [("SCHEDULED", "private")]
    assert alice.post(f"/api/interviews/{iid}/complete", json={}).status_code == 200


def test_follow_ups_belong_to_the_applications_owner(world, as_user):
    app_id = world.application(world.alice)
    alice, bob = as_user(world.alice), as_user(world.bob)
    base = f"/api/applications/{app_id}/follow-ups"
    made = alice.post(base, json={"subject": "private"})
    assert made.status_code == 201
    fid = made.get_json()["follow_up"]["id"]
    assert bob.get(base).status_code == 404
    assert bob.post(base, json={"subject": "x"}).status_code == 404
    for step in ("review", "approve", "send"):
        assert bob.post(f"/api/follow-ups/{fid}/{step}").status_code == 404
        assert alice.post(f"/api/follow-ups/{fid}/{step}").status_code == 200
    assert [r["status"] for r in alice.get(base).get_json()["follow_ups"]] == ["SENT"]


def test_feedback_is_kept_per_account(world, as_user):
    app_id = world.application(world.alice)
    body = {"application_id": app_id, "signal_type": "PREP_USEFUL", "value": "private"}
    assert as_user(world.alice).post("/api/feedback", json=body).status_code == 201
    bob = as_user(world.bob)
    assert bob.post("/api/feedback", json=body).status_code == 404
    for url in ("/api/feedback", f"/api/feedback?application_id={app_id}"):
        assert bob.get(url).get_json()["feedback"] == []
        assert len(as_user(world.alice).get(url).get_json()["feedback"]) == 1


# ── 1.6 Application status on job cards ───────────────────────────────────────

def test_job_cards_show_only_the_accounts_own_status(world, as_user):
    world.application(world.alice)
    for url in (f"/api/jobs/{world.job}", f"/api/jobs?q=Co{world.tag}&show_hidden=1"):
        def status(uid):
            d = as_user(uid).get(url).get_json()
            return (d.get("job") or d["jobs"][0])["application_status"]
        assert status(world.alice)["state"] == "APPLIED"
        assert status(world.bob) is None


# ── Today, export, and a server whose migration has not been run ──────────────

def test_today_is_ranked_separately_for_each_account(world, as_user):
    import ui.app as webapp
    with patch.object(webapp, "_ranked_feed", side_effect=lambda *a, **k: ([], 0)) as rank:
        for uid in (world.alice, world.bob, world.alice):
            assert as_user(uid).get("/api/today").status_code == 200
    assert rank.call_count == 2


def test_export_includes_profile_and_drafts(world, as_user):
    from core.services.auth_service import export_user_data
    as_user(world.alice).put("/api/profile", json={"target_roles": ["Alice Role"]})
    world.draft(world.alice)
    data = export_user_data(world.alice)
    assert data["user_profiles"][0]["profile_json"]["job_preferences"]["target_roles"] == ["Alice Role"]
    assert data["job_drafts"][0]["email_body"] == "Alice private body"
    assert export_user_data(world.bob)["job_drafts"] == []


def test_before_the_migration_personal_data_is_hidden_not_shared(world, as_user):
    old = world.new_job(status="draft", email_body="Old shared body", email_subject="Old")
    world.sql("ALTER TABLE job_drafts RENAME TO job_drafts_off")
    world.sql("ALTER TABLE user_profiles RENAME TO user_profiles_off")
    try:
        bob = as_user(world.bob)
        assert bob.get("/api/emails").get_json()["emails"] == []
        r = bob.get(f"/api/jobs/{old}")
        assert r.status_code == 200 and "Old shared body" not in r.get_data(as_text=True)
        assert bob.get("/api/profile").get_json()["profile"]["personal"]["name"] == "Bob"
        assert bob.put("/api/profile", json={"target_roles": ["X"]}).status_code == 503
        from core.services.auth_service import export_user_data
        assert export_user_data(world.bob)["job_drafts"] == []
    finally:
        world.sql("ALTER TABLE job_drafts_off RENAME TO job_drafts")
        world.sql("ALTER TABLE user_profiles_off RENAME TO user_profiles")


# ── Legacy application_tracker table (it has no owner column) ─────────────────

@pytest.fixture
def alices_tracker_row(world):
    """An overdue entry of Alice's in the old shared table. Returns its job_url."""
    url = f"https://tracker.example.test/{world.tag}"
    world.sql("INSERT INTO application_tracker (company, role, job_url, notes, application_status, follow_up_date, "
              "date_applied, created_at) VALUES ('AliceCo','Dev',%s,'Alice private note','applied',"
              "'2020-01-01','2999-01-01','2020-01-01')", (url,))
    yield url
    world.sql("DELETE FROM application_tracker WHERE job_url LIKE %s", (f"%{world.tag}%",))


@pytest.mark.parametrize("url", ["/api/tracker", "/api/tracker/followups"])
def test_legacy_tracker_entries_are_not_shown_to_another_account(world, as_user, alices_tracker_row, url):
    text = as_user(world.bob).get(url).get_data(as_text=True)
    assert "Alice" not in text and world.tag not in text


def test_legacy_tracker_entries_cannot_be_changed_by_another_account(world, as_user, alices_tracker_row):
    as_user(world.bob).post("/api/tracker", json={"job_url": alices_tracker_row, "company": "BobCo", "notes": "overwritten"})
    assert world.sql("SELECT company, notes FROM application_tracker WHERE job_url = %s", (alices_tracker_row,),
                     fetch=True) == [("AliceCo", "Alice private note")]
