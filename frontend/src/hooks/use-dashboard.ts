import { useQuery } from "@tanstack/react-query"
import { fetchAnalytics, fetchSystemStatus, fetchEmailStatus, fetchOutcomeOverview, fetchOutcomeInsights } from "@/api/dashboard"
import { fetchResumeStatus } from "@/api/resume"

/** These numbers change a few times a day, and opening a page refreshes them anyway. */
const POLL_MS = 5 * 60_000

export function useAnalytics() {
  return useQuery({
    queryKey: ["analytics"],
    queryFn: fetchAnalytics,
    refetchInterval: POLL_MS,
  })
}

export function useSystemStatus() {
  return useQuery({
    queryKey: ["systemStatus"],
    queryFn: fetchSystemStatus,
    refetchInterval: POLL_MS,
  })
}

export function useEmailStatus() {
  return useQuery({
    queryKey: ["emailStatus"],
    queryFn: fetchEmailStatus,
  })
}

export function useOutcomeOverview() {
  return useQuery({
    queryKey: ["outcomeOverview"],
    queryFn: fetchOutcomeOverview,
    refetchInterval: POLL_MS,
  })
}

export function useOutcomeInsights() {
  return useQuery({
    queryKey: ["outcomeInsights"],
    queryFn: fetchOutcomeInsights,
    refetchInterval: POLL_MS,
  })
}

export function useDashboard() {
  const analytics = useAnalytics()
  const status = useSystemStatus()
  const resume = useQuery({
    queryKey: ["resumeStatus"],
    queryFn: fetchResumeStatus,
  })
  const email = useEmailStatus()

  return {
    analytics: analytics.data,
    status: status.data,
    resume: resume.data,
    email: email.data,
    isLoading: analytics.isLoading || status.isLoading || resume.isLoading,
    // Only when there is nothing to show: a failed refresh keeps the numbers already on screen.
    error: (!analytics.data && analytics.error) || (!status.data && status.error) || null,
    retry: () => { analytics.refetch(); status.refetch() },
  }
}
