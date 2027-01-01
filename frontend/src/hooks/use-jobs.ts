import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query"
import { fetchJobs, fetchJobsMeta, fetchJobDetail, updateJobCompany, hideJob, unhideJob } from "@/api/jobs"
import type { JobListParams } from "@/api/jobs"

export function useJobs() {
  return useQuery({
    queryKey: ["jobs"],
    queryFn: () => fetchJobs(),
  })
}

export const DISCOVER_PAGE_SIZE = 30

export function useDiscoverJobs(params: JobListParams & { page?: number }) {
  const q = (params.q || "").trim()
  const experience = params.experience || "all"
  const page = Math.max(1, params.page || 1)
  const filters = {
    job_type: params.job_type, posted_within: params.posted_within, location: params.location,
    category: params.category, big_tech: params.big_tech, sort: params.sort,
    show_hidden: params.show_hidden, almost: params.almost,
  }
  return useQuery({
    queryKey: ["jobs", "discover", q, experience, page, filters],
    queryFn: () => fetchJobsMeta({ q, experience, page, page_size: DISCOVER_PAGE_SIZE, ...filters }),
    placeholderData: (prev) => prev,
  })
}

export function useJobDetail(jobId: number | null) {
  return useQuery({
    queryKey: ["job", jobId],
    queryFn: () => fetchJobDetail(jobId!),
    enabled: !!jobId,
  })
}

export function useUpdateJobCompany() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ jobId, company }: { jobId: number; company: string }) =>
      updateJobCompany(jobId, company),
    onSuccess: () => {
      queryClient.invalidateQueries({ queryKey: ["jobs"] })
    },
  })
}

export function useHideJob() {
  const queryClient = useQueryClient()
  return useMutation({
    mutationFn: ({ jobId, hide }: { jobId: number; hide: boolean }) =>
      hide ? hideJob(jobId) : unhideJob(jobId),
    meta: { failed: "change that job" },
    onSuccess: (_data, vars) => {
      queryClient.invalidateQueries({ queryKey: ["jobs"] })
      queryClient.invalidateQueries({ queryKey: ["jobs-prioritized"] })
      queryClient.invalidateQueries({ queryKey: ["job", vars.jobId] })
      queryClient.invalidateQueries({ queryKey: ["today"] })
    },
  })
}

export interface PrioritizedParams {
  company?: string
  page?: number
  page_size?: number
}

export function usePrioritizedJobs(enabled: boolean, params?: PrioritizedParams) {
  const company = (params?.company || "").trim()
  const page = Math.max(1, params?.page || 1)
  return useQuery({
    queryKey: ["jobs-prioritized", company, page],
    queryFn: async () => {
      const { fetchPrioritizedMeta } = await import("@/api/jobs")
      return fetchPrioritizedMeta({ company, page })
    },
    enabled,
    placeholderData: (prev) => prev,
  })
}
