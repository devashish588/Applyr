"""
Fit flags must reflect the experience years saved with the job.

The pipeline runs the fit rules on each new job before its experience years
are parsed, then saves the jobs that passed with fit_flags '[]'. The batch save
parses exp_min_years itself, so a job that asks for 11 years used to keep '[]'
and reach Today. The batch save now checks the rules again with the parsed years.

Runs on the isolated TEST database only (require_isolated_test_db never uses production).
"""
import json
import uuid

from tests.conftest import require_isolated_test_db


class _AnyRole:
    def matches(self, title):
        return True


def _exec(client, sql, args):
    conn = client._conn()
    try:
        with conn.cursor() as cur:
            cur.execute(sql, args)
            rows = cur.fetchall() if cur.description else None
        conn.commit()
        return rows
    finally:
        client._put_conn(conn)


def test_years_parsed_at_save_flag_a_job_that_passed_the_first_check(monkeypatch):
    client = require_isolated_test_db()
    if not client.jobs_has_fit_flags():
        import pytest
        pytest.skip("test DB has no fit_flags column (migration 029)")
    _exec(client, "ALTER TABLE jobs ADD COLUMN IF NOT EXISTS needs_review INTEGER DEFAULT 0", ())
    import core.services.experience_bands as bands
    import core.services.fit_rules as fit_rules
    entry_profile = {"job_preferences": {"experience_level": "entry"}}
    monkeypatch.setattr(fit_rules, "fit_context", lambda max_age=300.0: (entry_profile, {}, _AnyRole()))
    # The JD wording the first check's regex misses but the save-time parser reads as 11 years.
    monkeypatch.setattr(bands, "parse_min_max", lambda text: (11.0, None))

    marker = f"fitlate-{uuid.uuid4().hex[:8]}"
    url = f"https://example.test/{marker}/java"
    job = {"title": "Java Full Stack Developer", "company": f"Co {marker}", "url": url,
           "source": "test", "location": "Bengaluru, India", "type": "fulltime",
           "jd_text": "Java, Spring Boot, React. Minimum eleven years in the field."}
    try:
        first = fit_rules.check(job, entry_profile, {}, _AnyRole())
        assert first == []  # passes before the years are known, as in the pipeline
        assert client.insert_jobs_batch([(job, first)], status="found") == 1
        (exp_min, flags), = _exec(client, "SELECT exp_min_years, fit_flags FROM jobs WHERE url = %s", (url,))
        assert exp_min == 11.0
        assert "Asks for 11+ years" in json.loads(flags)
    finally:
        _exec(client, "DELETE FROM jobs WHERE url = %s", (url,))
