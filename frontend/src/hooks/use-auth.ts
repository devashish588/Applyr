import { useQuery, useMutation } from "@tanstack/react-query"
import type { AxiosError } from "axios"
import { fetchMe, logout } from "@/api/auth"

export function useAuth() {
  return useQuery({
    queryKey: ["auth", "me"],
    queryFn: fetchMe,
    staleTime: 60000,
    // A sleeping server times out or answers 502/503 until it is up: keep asking.
    retry: (_count, err) => ((err as AxiosError)?.response?.status ?? 500) >= 500,
    retryDelay: 3000,
  })
}

export function useLogout() {
  return useMutation({
    mutationFn: logout,
    meta: { failed: "sign you out" },
    // A full reload drops everything this account had on screen or in memory.
    onSuccess: () => window.location.assign("/"),
  })
}
