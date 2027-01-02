import client from "./client"

export interface SentEmail {
  id: number
  /** "contact": to someone Applyr found. "job": a draft sent to the address in the post. */
  kind: "contact" | "job"
  to_email: string | null
  name: string | null
  company: string | null
  title: string | null
  job_id: number | null
  subject: string | null
  body: string | null
  state: "sent" | "replied" | "bounced"
  at: string | null
  replied_at: string | null
}

export async function fetchSentEmails(jobId?: number): Promise<SentEmail[]> {
  const { data } = await client.get("/api/sent-emails", { params: jobId ? { job_id: jobId } : {} })
  return data.emails || []
}
