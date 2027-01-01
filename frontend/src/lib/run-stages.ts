import type { PipelineEvent } from "@/types/api"

/** What a discovery run goes through, in order. */
export const RUN_STAGES = [
  "Reading job sites",
  "Removing repeats and poor fits",
  "Scoring jobs against your resume",
  "Finding people to contact",
] as const

const STAGE_OF: Record<string, number> = {
  discover: 0, source_start: 0, source_done: 0,
  dedup: 1, jobs_saved: 1,
  scoring: 2, process_job: 2, job_done: 2, tailoring: 2, discover_recruiter: 2, draft_email: 2, job_error: 2,
  contacts: 3,
}

/** The stage a run has reached; -1 before the first. */
export function stageReached(events: PipelineEvent[]): number {
  return events.reduce((top, e) => Math.max(top, STAGE_OF[e.step] ?? -1), -1)
}

/** "4:05", from seconds. */
export function clock(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds))
  return `${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`
}
