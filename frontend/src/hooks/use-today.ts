import { useQuery, useQueryClient } from "@tanstack/react-query"
import { fetchToday } from "@/api/today"

export function useToday() {
  return useQuery({ queryKey: ["today"], queryFn: () => fetchToday(), staleTime: 60_000 })
}

/** Re-rank now instead of using the list ranked in the last 10 minutes. */
export function useRefreshToday() {
  const queryClient = useQueryClient()
  return async () => {
    const data = await fetchToday(true)
    queryClient.setQueryData(["today"], data)
  }
}
