import { BrowserRouter, Routes, Route, Navigate, useLocation } from "react-router-dom"
import { QueryClient, QueryClientProvider } from "@tanstack/react-query"
import type { AxiosError } from "axios"
import { ErrorBoundary } from "@/components/error-boundary"
import { AppLayout } from "@/components/layout/app-layout"
import DashboardPage from "@/pages/dashboard"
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


const queryClient = new QueryClient({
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

export default function App() {
  return (
    <ErrorBoundary>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <Routes>
          <Route element={<AppLayout />}>
            <Route path="/" element={<DashboardPage />} />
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
        </Routes>
      </BrowserRouter>
    </QueryClientProvider>
    </ErrorBoundary>
  )
}

