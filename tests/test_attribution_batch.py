"""Batch source attribution for repeat jobs (runs on the isolated TEST database only).

A discovery run used to record each repeat job with several round trips and a
full jobs-table scan, which took minutes for a few hundred repeats; the batch
must find the same jobs (by URL, canonical id, and same title/company/location
on another host) and write one row per job and source.
"""
import uuid

from tests.conftest import require_isolated_test_db
from tests.test_job_hide import _exec, _one, _wipe


def test_batch_attribution_matches_like_single_calls():
    client = require_isolated_test_db()
    from core.services.job_attribution_service import JobAttributionService
    m = f"attr-{uuid.uuid4().hex[:8]}"
    try:
        # job_source_attributions.source_id references job_sources, as in a real run
        _exec(client, "INSERT INTO job_sources (id, name, url, host, enabled, source_type, adapter, created_at, updated_at)"
                      " VALUES (%s,%s,%s,%s,TRUE,'ats','ATSAdapter','2026-01-01','2026-01-01')",
              (f"src-{m}", "Test", "https://attr.io", "attr.io"))
        for path, canon in (("a", f"{m}-a"), ("b", f"{m}-b")):
            _exec(client, "INSERT INTO jobs (title, company, location, type, url, jd_text, canonical_id, source)"
                          " VALUES (%s,%s,%s,%s,%s,%s,%s,%s)",
                  (f"Backend Engineer {path}", f"AttrCo {m}", "Remote", "fulltime",
                   f"https://attr.io/{m}/{path}", "role", canon, "test"))
        a = _one(client, "SELECT id FROM jobs WHERE url=%s", (f"https://attr.io/{m}/a",))[0]
        b = _one(client, "SELECT id FROM jobs WHERE url=%s", (f"https://attr.io/{m}/b",))[0]
        base = dict(source_id=f"src-{m}", source_name="Test", host="attr.io", mode="ats", adapter="ATSAdapter")
        items = [
            dict(base, source_url=f"https://attr.io/{m}/a", job_url=f"https://attr.io/{m}/a"),          # by URL
            dict(base, source_url=f"https://attr.io/{m}/a", job_url=f"https://attr.io/{m}/a"),          # same again
            dict(base, source_url=f"https://x.io/{m}/b", job_url=f"https://x.io/{m}/b", canonical_id=f"{m}-b"),  # by canonical id
            dict(base, source_url=f"https://y.io/{m}/b", job_url=f"https://y.io/{m}/b", canonical_id="no-such",
                 title="Backend Engineer b", company=f"AttrCo {m}", location="Remote"),                 # same job, other host
            dict(base, source_url=f"https://z.io/{m}/none", job_url=f"https://z.io/{m}/none"),          # unknown job
        ]
        assert JobAttributionService().record_observations(items) == 3
        got = _one(client, "SELECT COUNT(*), COUNT(*) FILTER (WHERE canonical_job_id=%s), "
                           "COUNT(*) FILTER (WHERE canonical_job_id=%s) FROM job_source_attributions "
                           "WHERE source_id=%s", (a, b, f"src-{m}"))
        assert tuple(got) == (3, 1, 2)
        # running it again only refreshes last_seen_at
        JobAttributionService().record_observations(items)
        assert _one(client, "SELECT COUNT(*) FROM job_source_attributions WHERE source_id=%s", (f"src-{m}",))[0] == 3
    finally:
        _exec(client, "DELETE FROM job_source_attributions WHERE source_id=%s", (f"src-{m}",))
        _exec(client, "DELETE FROM job_sources WHERE id=%s", (f"src-{m}",))
        _wipe(client, m)
