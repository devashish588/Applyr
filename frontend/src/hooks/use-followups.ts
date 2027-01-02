import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { fetchFollowUps, syncFollowUps } from "@/api/followups"

export function useFollowUps() {
  return useQuery({ queryKey: ["followups"], queryFn: fetchFollowUps, staleTime: 60_000 })
}

export function useSyncFollowUps() {
  const queryClient = useQueryClient()
  return useMutation({
    meta: { failed: "check Gmail" },
    mutationFn: syncFollowUps,
    onSuccess: (data) => queryClient.setQueryData(["followups"], data),
  })
}
