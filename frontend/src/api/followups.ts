import client from "./client"

/** One outreach email, as the follow-up tracker sees it (core/services/reply_tracker.py). */
export interface FollowUpItem {
  id: number
  to_email: string
  subject?: string | null
  state: "draft" | "opened" | "sent" | "replied" | "bounced"
  created_at?: string | null
  sent_at?: string | null
  replied_at?: string | null
  reply_subject?: string | null
  contact_name?: string | null
  contact_role?: string | null
  job_id?: number | null
  job_title?: string | null
  job_company?: string | null
  days_waiting?: number
}

export interface FollowUps {
  gmail: string
  /** True once Gmail allows reading message headers (never bodies). */
  can_read_replies: boolean
  synced_at?: string | null
  tracked: number
  replies: FollowUpItem[]
  follow_ups_due: FollowUpItem[]
  not_sent: FollowUpItem[]
}

export async function fetchFollowUps(): Promise<FollowUps> {
  const { data } = await client.get("/api/followups")
  return data
}

export async function syncFollowUps(): Promise<FollowUps & { sync?: { ok: boolean; reason?: string } }> {
  const { data } = await client.post("/api/followups/sync", {}, { timeout: 120000 })
  return data
}
