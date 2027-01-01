import { BrowserRouter, Routes, Route, Navigate, useLocation } from "react-router-dom"
import { MutationCache, QueryCache, QueryClient, QueryClientProvider, useQuery } from "@tanstack/react-query"
import type { AxiosError } from "axios"
import { ErrorBoundary } from "@/components/error-boundary"
import { AuthGate } from "@/components/auth-gate"
import { AppLayout } from "@/components/layout/app-layout"
import DashboardPage from "@/pages/dashboard"
import ForYouPage from "@/pages/for-you"
import WelcomePage, { welcomeSkipped } from "@/pages/welcome"
import { fetchOnboarding } from "@/api/onboarding"
import JobsPage from "@/pages/jobs"
import ApplicationsPage from "@/pages/applications"
import PipelineRunPage from "@/pages/pipeline-run"
import ResumeStudioPage from "@/pages/resume-studio"
import NetworkingPage from "@/pages/networking"
import AnalyticsPage from "@/pages/analytics"
import SettingsPage from "@/pages/settings"
import CopilotPage from "@/pages/copilot"
import StudioPage from "@/pages/studio"
import JobDetailPage from "@/pages/job-detail"
import ApplicationDetailPage from "@/pages/application-detail"
import NotFoundPage from "@/pages/not-found"

/** A 401 can mean the session ended: ask again who is signed in, and AuthGate shows the sign-in page. */
function checkSession(err: unknown) {
  if ((err as AxiosError)?.response?.status === 401) queryClient.invalidateQueries({ queryKey: ["auth", "me"] })
}

const queryClient: QueryClient = new QueryClient({
  queryCache: new QueryCache({ onError: checkSession }),
  mutationCache: new MutationCache({ onError: checkSession }),
  defaultOptions: {
    queries: {
      // Asking again right away can't fix "sign in first" or "too many requests".
      retry: (count, err) => ![401, 429].includes((err as AxiosError)?.response?.status ?? 0) && count < 1,
      refetchOnWindowFocus: false,
      staleTime: 30000,
    },
  },
})

/** Old URLs of pages merged into tabs (PRD R11): keep their query, e.g. ?appId= */
function MovedTo({ path, tab }: { path: string; tab: string }) {
  const { search } = useLocation()
  const params = new URLSearchParams(search)
  params.set("tab", tab)
  return <Navigate to={`${path}?${params.toString()}`} replace />
}

/** A new account sets itself up first; everyone else gets For you. */
function Home() {
  const skipped = welcomeSkipped()
  const { data } = useQuery({ queryKey: ["onboarding"], queryFn: fetchOnboarding, enabled: !skipped })
  if (!skipped && data && data.step !== "done") return <Navigate to="/welcome" replace />
  return <ForYouPage />
}

export default function App() {
  return (
    <ErrorBoundary>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <Routes>
          <Route element={<AuthGate />}>
          <Route path="/welcome" element={<WelcomePage />} />
          <Route element={<AppLayout />}>
            <Route path="/" element={<Home />} />
            <Route path="/progress" element={<DashboardPage />} />
            <Route path="/discover" element={<JobsPage />} />
            <Route path="/opportunities" element={<ApplicationsPage />} />
            <Route path="/pipeline" element={<MovedTo path="/discover" tab="sources" />} />
            <Route path="/pipeline/:runId" element={<PipelineRunPage />} />
            <Route path="/resume" element={<ResumeStudioPage />} />
            <Route path="/copilot" element={<CopilotPage />} />
            <Route path="/interview" element={<MovedTo path="/opportunities" tab="interview" />} />
            <Route path="/studio/:jobId" element={<StudioPage />} />
            <Route path="/jobs/:jobId" element={<JobDetailPage />} />
            <Route path="/applications/:appId" element={<ApplicationDetailPage />} />
            <Route path="/network" element={<NetworkingPage />} />
            <Route path="/inbox" element={<MovedTo path="/opportunities" tab="drafts" />} />
            <Route path="/analytics" element={<AnalyticsPage />} />

            <Route path="/settings" element={<SettingsPage />} />
          </Route>
          </Route>
          <Route path="/login" element={<Navigate to="/" replace />} />
          <Route path="/jobs" element={<Navigate to="/discover" replace />} />
          <Route path="*" element={<NotFoundPage />} />
        </Routes>
      </BrowserRouter>
    </QueryClientProvider>
    </ErrorBoundary>
  )
}

