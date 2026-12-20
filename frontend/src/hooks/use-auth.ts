import { useQuery, useMutation, useQueryClient } from "@tanstack/react-query"
import { fetchMe, logout } from "@/api/auth"

export function useAuth() {
  return useQuery({
    queryKey: ["auth", "me"],
    queryFn: fetchMe,
    staleTime: 60000,
  })
}

export function useLogout() {
  const qc = useQueryClient()
  return useMutation({
    mutationFn: logout,
    onSuccess: () => {
      qc.clear()
    },
  })
}
