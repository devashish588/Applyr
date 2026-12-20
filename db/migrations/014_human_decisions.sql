-- Phase 15 — Human Decision Pilot Instrumentation (additive, idempotent)
-- Captures explicit human decisions for pilot evaluation, no ML, no new service.
-- Each decision is an event with latest state derived from latest row per job.

CREATE TABLE IF NOT EXISTS human_decisions (
    id SERIAL PRIMARY KEY,
    job_id INTEGER NOT NULL REFERENCES jobs(id) ON DELETE CASCADE,
    canonical_id TEXT,
    human_decision TEXT NOT NULL CHECK (human_decision IN ('SHORTLIST','SKIP','APPLY')),
    human_decision_reason TEXT CHECK (char_length(human_decision_reason) <= 100),
    match_score_at_decision INTEGER,
    priority_at_decision TEXT,
    shortlisting_at_decision TEXT,
    background_at_decision TEXT,
    competition_at_decision TEXT,
    freshness_at_decision TEXT,
    source_provenance_at_decision TEXT,
    source TEXT,
    hosted_on TEXT,
    company TEXT,
    title TEXT,
    decision_started_at TIMESTAMP,
    decision_recorded_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
    duration_seconds INTEGER,
    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
);
CREATE INDEX IF NOT EXISTS idx_human_decisions_job_id ON human_decisions(job_id);
CREATE INDEX IF NOT EXISTS idx_human_decisions_canonical ON human_decisions(canonical_id);
CREATE INDEX IF NOT EXISTS idx_human_decisions_decision ON human_decisions(human_decision);
CREATE INDEX IF NOT EXISTS idx_human_decisions_recorded ON human_decisions(decision_recorded_at);
