import { useQuery, useMutation, useQueryClient, type QueryClient } from "@tanstack/react-query"
import {
  fetchApplications, fetchApplication, createApplication, markApplied, removeApplication, saveApplicationDetails,
  fetchApplicationTimeline, fetchBoard, moveApplication, type ApplicationDetails, type BoardColumn,
} from "@/api/applications"

/** Everything on screen that shows where an application is. One list, so no page is left showing the old place. */
export function applicationsChanged(qc: QueryClient) {
  for (const k of ["applications", "applications-board", "application", "application-timeline", "interviews", "application-followups",
    "job", "jobs", "today", "coming-up", "analytics", "outcomeOverview", "outcomeInsights"]) qc.invalidateQueries({ queryKey: [k] })
}

export function useApplications() {
  return useQuery({ queryKey: ["applications"], queryFn: fetchApplications })
}

export function useApplication(appId: number | null) {
  return useQuery({ queryKey: ["application", appId], queryFn: () => fetchApplication(appId!), enabled: !!appId })
}

export function useApplicationTimeline(appId: number | null) {
  return useQuery({ queryKey: ["application-timeline", appId], queryFn: () => fetchApplicationTimeline(appId!), enabled: !!appId })
}

export function useCreateApplication() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (jobId: number) => createApplication(jobId),
    meta: { failed: "save that job" },
    onSuccess: () => applicationsChanged(qc),
  })
}

export function useMarkApplied() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (jobId: number) => markApplied(jobId),
    meta: { failed: "mark it as applied" },
    onSuccess: () => applicationsChanged(qc),
  })
}

export function useBoard() {
  return useQuery({ queryKey: ["applications-board"], queryFn: fetchBoard, staleTime: 30_000 })
}

export function useMoveApplication() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ appId, column, outcome }: { appId: number; column: BoardColumn; outcome?: string }) =>
      moveApplication(appId, column, outcome),
    meta: { failed: "move that application" },
    onSettled: () => applicationsChanged(qc),
  })
}

export function useRemoveApplication() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (appId: number) => removeApplication(appId),
    meta: { failed: "remove that job" },
    onSuccess: () => applicationsChanged(qc),
  })
}

export function useSaveDetails(appId: number) {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (details: ApplicationDetails) => saveApplicationDetails(appId, details),
    onSuccess: (app) => {
      qc.setQueryData(["application", appId], app)
      qc.invalidateQueries({ queryKey: ["applications-board"] })
    },
  })
}
