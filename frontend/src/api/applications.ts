import client from "./client"

export async function fetchApplications(): Promise<any[]> {
  const { data } = await client.get("/api/applications")
  return data.applications || []
}

export async function createApplication(jobId: number): Promise<any> {
  const { data } = await client.post("/api/applications", { job_id: jobId })
  return data.application
}

/** One application with its outcome, board column and what is known about the job. */
export interface Application {
  id: number
  job_id: number | null
  current_state: string
  column: BoardColumn
  job_title_snapshot: string | null
  company_snapshot: string | null
  location: string | null
  url: string | null
  job_closed_at: string | null
  created_at: string | null
  submitted_at: string | null
  last_state_change_at: string | null
  outcome: string
  notes?: string | null
  deadline?: string | null
  pay?: string | null
}

export interface ApplicationDetails { notes?: string; deadline?: string | null; pay?: string }

export async function fetchApplication(appId: number): Promise<Application> {
  const { data } = await client.get(`/api/applications/${appId}`)
  return data.application
}

export async function saveApplicationDetails(appId: number, details: ApplicationDetails): Promise<Application> {
  const { data } = await client.put(`/api/applications/${appId}/details`, details)
  return data.application
}

/** "I've applied": saves the job first when it isn't on the board yet. */
export async function markApplied(jobId: number): Promise<{ id: number }> {
  const { data } = await client.post("/api/applications", { job_id: jobId, applied: true })
  return data.application
}

export async function removeApplication(appId: number): Promise<void> {
  await client.delete(`/api/applications/${appId}`)
}

export async function fetchApplicationTimeline(appId: number): Promise<any[]> {
  const { data } = await client.get(`/api/applications/${appId}/timeline`)
  return data.timeline || []
}

export type BoardColumn = "saved" | "applied" | "interview" | "offer" | "closed"

/** One card on the Applications board (GET /api/applications/board). */
export interface BoardCard {
  id: number
  job_id: number | null
  current_state: string
  job_title_snapshot?: string | null
  company_snapshot?: string | null
  location?: string | null
  url?: string | null
  created_at?: string | null
  submitted_at?: string | null
  last_state_change_at?: string | null
  outcome?: string | null
  outcome_reason?: string | null
  job_closed_at?: string | null
  deadline?: string | null
  next_interview?: string | null
  column: BoardColumn
}

export interface Board {
  columns: Record<BoardColumn, BoardCard[]>
  order: BoardColumn[]
  total: number
}

export async function fetchBoard(): Promise<Board> {
  const { data } = await client.get("/api/applications/board")
  return data
}

export async function moveApplication(appId: number, column: BoardColumn, outcome?: string): Promise<any> {
  const { data } = await client.post(`/api/applications/${appId}/move`, { column, outcome })
  return data.application
}
