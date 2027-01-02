import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query"
import { fetchJobs, fetchJobsMeta, fetchJobDetail, hideJob, unhideJob } from "@/api/jobs"
import { showDone, showError } from "@/store/toast-store"
import { errorReason } from "@/lib/utils"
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
    show_hidden: params.show_hidden, almost: params.almost, hidden_only: params.hidden_only,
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
      if (vars.hide) showDone("Hidden. You can find it again under Jobs you hid.", () => {
        unhideJob(vars.jobId)
          .then(() => { for (const k of ["jobs", "jobs-prioritized", "job", "today"]) queryClient.invalidateQueries({ queryKey: [k] }) })
          .catch((e) => showError(`Couldn't bring it back. ${errorReason(e)}`))
      })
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
