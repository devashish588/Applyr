import client from "./client"
import type { Job, MatchDetails } from "@/types/api"

export interface JobListParams {
  q?: string
  experience?: string
  page?: number
  page_size?: number
  // Discover filters (see core/services/job_filters.py for allowed values)
  job_type?: string
  posted_within?: string
  location?: string
  category?: string
  big_tech?: boolean
  sort?: string
  /** Include closed jobs and jobs that failed the real-job check. */
  show_hidden?: boolean
  /** Only the jobs that miss one rule by a little. */
  almost?: boolean
}

/** Filter keys stored in the Discover URL (and remembered between visits). */
export const DISCOVER_FILTER_KEYS = ["experience", "job_type", "posted_within", "location", "category", "big_tech", "sort"] as const

export interface JobListResult {
  jobs: Job[]
  total: number
  total_library: number
  visible: number
  filtered_total?: number
  page?: number
  page_size?: number
  total_pages?: number
  has_next?: boolean
  has_previous?: boolean
  /** Jobs kept out by the real-job check (shown with show_hidden). */
  trust_hidden?: number
}

function jobListQuery(params?: JobListParams): string {
  const sp = new URLSearchParams()
  if (params?.q?.trim()) sp.set("q", params.q.trim())
  if (params?.experience && params.experience !== "all") sp.set("experience", params.experience)
  if (params?.page && params.page > 1) sp.set("page", String(params.page))
  if (params?.page_size && params.page_size !== 100) sp.set("page_size", String(params.page_size))
  for (const key of ["job_type", "posted_within", "location", "category", "sort"] as const) {
    const v = params?.[key]
    if (v && v !== "all") sp.set(key, v)
  }
  if (params?.big_tech) sp.set("big_tech", "1")
  if (params?.show_hidden) sp.set("show_hidden", "1")
  if (params?.almost) sp.set("view", "almost")
  const qs = sp.toString()
  return qs ? `/api/jobs?${qs}` : "/api/jobs"
}

export async function fetchJobsMeta(params?: JobListParams): Promise<JobListResult> {
  const { data } = await client.get(jobListQuery(params))
  return {
    jobs: data.jobs || [],
    total: data.total ?? (data.jobs || []).length,
    total_library: data.total_library ?? (data.jobs || []).length,
    visible: data.visible ?? (data.jobs || []).length,
    filtered_total: data.filtered_total,
    page: data.page,
    page_size: data.page_size,
    total_pages: data.total_pages,
    has_next: data.has_next,
    has_previous: data.has_previous,
    trust_hidden: data.trust_hidden ?? 0,
  }
}

export async function fetchJobs(params?: JobListParams): Promise<Job[]> {
  return (await fetchJobsMeta(params)).jobs
}

export async function fetchJobDetail(jobId: number): Promise<{ job: Job; match: MatchDetails | null }> {
  const { data } = await client.get(`/api/jobs/${jobId}`)
  return { job: data.job, match: data.match || null }
}

export async function fetchJobMatch(jobId: number): Promise<MatchDetails> {
  const { data } = await client.get(`/api/jobs/${jobId}/match`)
  return data.match
}

export async function updateJobCompany(jobId: number, company: string): Promise<void> {
  await client.post(`/api/jobs/${jobId}/company`, { company })
}

export async function hideJob(jobId: number): Promise<{ success: boolean; canonical_job_id?: number; affected?: number }> {
  const { data } = await client.post(`/api/jobs/${jobId}/hide`)
  return data
}

export async function unhideJob(jobId: number): Promise<{ success: boolean; canonical_job_id?: number; affected?: number }> {
  const { data } = await client.post(`/api/jobs/${jobId}/unhide`)
  return data
}

export interface PrioritizedResult {
  jobs: any[]
  total: number
  filtered_total?: number
  page?: number
  page_size?: number
  total_pages?: number
  has_next?: boolean
  has_previous?: boolean
}

export async function fetchPrioritizedJobs(params?: { company?: string; page?: number; page_size?: number }): Promise<any[]> {
  return (await fetchPrioritizedMeta(params)).jobs
}

export async function fetchPrioritizedMeta(params?: { company?: string; page?: number; page_size?: number }): Promise<PrioritizedResult> {
  const sp = new URLSearchParams()
  if (params?.company?.trim()) sp.set("company", params.company.trim())
  if (params?.page && params.page > 1) sp.set("page", String(params.page))
  if (params?.page_size && params.page_size !== 30) sp.set("page_size", String(params.page_size))
  const qs = sp.toString()
  const { data } = await client.get(qs ? `/api/jobs/prioritized?${qs}` : "/api/jobs/prioritized")
  return {
    jobs: data.jobs || [],
    total: data.total ?? (data.jobs || []).length,
    filtered_total: data.filtered_total,
    page: data.page,
    page_size: data.page_size,
    total_pages: data.total_pages,
    has_next: data.has_next,
    has_previous: data.has_previous,
  }
}

export async function fetchJobPriority(jobId: number): Promise<any> {
  const { data } = await client.get(`/api/jobs/${jobId}/priority`)
  return data.priority
}
