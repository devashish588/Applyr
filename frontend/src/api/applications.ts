import client from "./client"

export async function fetchApplications(): Promise<any[]> {
  const { data } = await client.get("/api/applications")
  return data.applications || []
}

export async function createApplication(jobId: number): Promise<any> {
  const { data } = await client.post("/api/applications", { job_id: jobId })
  return data.application
}

export async function fetchApplication(appId: number): Promise<any> {
  const { data } = await client.get(`/api/applications/${appId}`)
  return data.application || data
}

export async function updateApplicationState(appId: number, state: string): Promise<any> {
  const { data } = await client.patch(`/api/applications/${appId}`, { state })
  return data.application
}

export async function applyApplication(appId: number): Promise<any> {
  const { data } = await client.post(`/api/applications/${appId}/apply`)
  return data.application
}

export async function postOutcome(appId: number, outcome: string, reason?: string): Promise<any> {
  const { data } = await client.post(`/api/applications/${appId}/outcome`, { outcome, reason })
  return data.application
}

export async function postApplicationEvent(appId: number, event_type: string, payload?: any): Promise<any> {
  const { data } = await client.post(`/api/applications/${appId}/events`, { event_type, payload })
  return data.event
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
