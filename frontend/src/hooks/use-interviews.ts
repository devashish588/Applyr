import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query"
import { fetchInterviews, createInterview, completeInterview, cancelInterview, fetchFollowUps, writeFollowUp, updateFollowUp, type NewInterview } from "@/api/interviews"
import { applicationsChanged } from "./use-applications"

export function useInterviews(appId: number | null) {
  return useQuery({ queryKey: ["interviews", appId], queryFn: () => fetchInterviews(appId!), enabled: !!appId })
}

/** Shows its own message beside the form. */
export function useCreateInterview() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ appId, payload }: { appId: number; payload: NewInterview }) => createInterview(appId, payload),
    onSuccess: () => applicationsChanged(qc),
  })
}

export function useEndInterview() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ id, how }: { id: number; how: "done" | "cancelled" }) => (how === "done" ? completeInterview(id) : cancelInterview(id)),
    meta: { failed: "change that interview" },
    onSettled: () => applicationsChanged(qc),
  })
}

export function useFollowUps(appId: number | null) {
  return useQuery({ queryKey: ["application-followups", appId], queryFn: () => fetchFollowUps(appId!), enabled: !!appId })
}

export function useWriteFollowUp() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: (appId: number) => writeFollowUp(appId),
    meta: { failed: "start a follow-up" },
    onSuccess: () => qc.invalidateQueries({ queryKey: ["application-followups"] }),
  })
}

/** Shows its own message beside the text. */
export function useUpdateFollowUp() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: ({ id, ...fields }: { id: number; subject?: string; message?: string; status?: "SENT" | "CANCELLED" }) => updateFollowUp(id, fields),
    onSuccess: () => { for (const k of ["application-followups", "application-timeline"]) qc.invalidateQueries({ queryKey: [k] }) },
  })
}
