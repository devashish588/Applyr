import client from "./client"

export interface Interview {
  id: number
  stage: string
  status: "SCHEDULED" | "COMPLETED" | "CANCELLED"
  scheduled_at: string | null
  notes: string | null
}

export interface NewInterview { stage: string; scheduled_at: string | null; notes?: string }

export interface FollowUp {
  id: number
  status: "DRAFT" | "REVIEW" | "APPROVED" | "SENT" | "CANCELLED"
  subject: string | null
  message_preview: string | null
  sent_at: string | null
}

export async function fetchInterviews(appId: number): Promise<Interview[]> {
  const { data } = await client.get(`/api/applications/${appId}/interviews`)
  return data.interviews || []
}
export async function createInterview(appId: number, payload: NewInterview): Promise<Interview> {
  const { data } = await client.post(`/api/applications/${appId}/interviews`, payload)
  return data.interview
}
export async function completeInterview(interviewId: number): Promise<Interview> {
  const { data } = await client.post(`/api/interviews/${interviewId}/complete`, {})
  return data.interview
}
export async function cancelInterview(interviewId: number): Promise<Interview> {
  const { data } = await client.post(`/api/interviews/${interviewId}/cancel`)
  return data.interview
}
export async function fetchInterviewPrep(appId: number) {
  const { data } = await client.get(`/api/applications/${appId}/interview-prep`)
  return data.prep
}
export async function fetchFollowUps(appId: number): Promise<FollowUp[]> {
  const { data } = await client.get(`/api/applications/${appId}/follow-ups`)
  return data.follow_ups || []
}
/** A new follow-up with a first version of the text, from your resume and this application. */
export async function writeFollowUp(appId: number): Promise<FollowUp> {
  const { data } = await client.post(`/api/applications/${appId}/follow-ups`, { write: true })
  return data.follow_up
}
export async function updateFollowUp(id: number, fields: { subject?: string; message?: string; status?: "SENT" | "CANCELLED" }): Promise<FollowUp> {
  const { data } = await client.patch(`/api/follow-ups/${id}`, fields)
  return data.follow_up
}
