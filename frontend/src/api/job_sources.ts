import client from "./client"

export type JobSource = {
  id: string
  name: string
  url: string
  host: string
  enabled: boolean
  source_type: string
  adapter: string
  created_at: string
  updated_at: string
  last_run_at?: string | null
  last_success_at?: string | null
  last_failure_at?: string | null
  last_job_count: number
  last_duration_ms: number
  failure_category?: string | null
  last_error?: string | null
}

export async function fetchJobSources(): Promise<{ sources: JobSource[]; total: number; can_edit: boolean }> {
  const { data } = await client.get("/api/job-sources")
  return data
}

export async function createJobSource(payload: { url: string; name?: string; enabled?: boolean; source_type?: string }) {
  const { data } = await client.post("/api/job-sources", payload)
  return data.source as JobSource
}

export async function updateJobSource(id: string, payload: Partial<JobSource>) {
  const { data } = await client.put(`/api/job-sources/${id}`, payload)
  return data.source as JobSource
}

export async function deleteJobSource(id: string) {
  const { data } = await client.delete(`/api/job-sources/${id}`)
  return data
}

export async function testJobSource(id: string) {
  const { data } = await client.post(`/api/job-sources/${id}/test`)
  return data.result as { source_id: string; status: string; adapter: string; jobs_found: number; failure_category: string; error?: string; duration_ms: number; sample: any[] }
}

export async function fetchJobSourcesHealth() {
  const { data } = await client.get("/api/job-sources/health")
  return data as { success: boolean; configured: number; enabled: number; sources: any[]; recent_runs: any[] }
}

export async function fetchJobSourcesForJob(jobId: number) {
  const { data } = await client.get(`/api/jobs/${jobId}/sources`)
  return data as { success: boolean; job_id: number; sources: { source_id: string; name: string; label: string; through_search: boolean; host: string; mode: string; adapter: string; url: string; first_seen: string; last_seen: string }[]; primary: any; count: number }
}

export async function fetchDiversity() {
  const { data } = await client.get("/api/sources/diversity")
  return data as { success: boolean; total_canonical: number; diversity: { source: string; count: number; pct: number }[]; concentration_warning: string | null; new_jobs_last_run: number }
}

type Named = { id: string; name: string }

/** The latest discovery run; every text here is already in plain words. */
export type LatestRun = {
  run: { run_id: string; started_at: string | null; finished_at: string | null } | null
  warnings: { code: string; text: string; at?: string | null }[]
  counts: { tried: number; read: number; skipped: number; failed: number; off: number; not_in_run: number }
  failed: (Named & { reason: string; backup: string | null; last_worked: string | null })[]
  skipped: { reason: string; count: number; names: string[] }[]
  read: (Named & { jobs: number })[]
  off: (Named & { never_run: boolean })[]
  not_in_run: Named[]
}

export async function fetchLatestRun(): Promise<LatestRun> {
  const { data } = await client.get("/api/sources/latest-run")
  return data
}
