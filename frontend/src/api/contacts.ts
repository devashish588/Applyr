import client from "./client"

export type EmailStatus = "published" | "verified" | "unconfirmed" | "invalid"

export interface ContactEmail {
  email: string
  status: EmailStatus
  status_text: string
  source: string
  format?: string | null
  checked_at: string
  note?: string
  draft_allowed: boolean
}

export interface ContactEvidence {
  source_url: string
  claim: string
}

export interface FoundContact {
  id?: number
  name: string
  role: string
  score: number
  reasons: string[]
  evidence: ContactEvidence[]
  email: ContactEmail | null
  /** Why no address is shown, when there isn't one. */
  email_note?: string
  linkedin?: LinkedInLink
}

export interface LinkedInLink {
  url: string
  /** False when url is a LinkedIn search for the name, not a profile. */
  is_profile: boolean
  /** A connection note to paste, within LinkedIn's length limit. */
  note: string
}

/** Someone a web search places at the company; not checked against its website. */
export interface LinkedInPerson {
  name: string
  headline: string
  url: string
  note: string
}

export interface QueuedContact extends ContactSearch {
  saved_job: { id: number; title: string; company: string; url: string; fit_score: number | null }
}

export interface ContactResult {
  job: { title: string; company: string; location: string; domain: string; url: string; domain_source: string }
  domain: string
  contact: FoundContact | null
  alternates: FoundContact[]
  format: { name: string; examples: number; source: string } | null
  people_considered: number
  pages_read: string[]
  fallback: { inbox: (ContactEmail & { contact_id?: number }) | null; careers_url: string | null } | null
  notes: string[]
  linkedin_people?: LinkedInPerson[]
}

export interface ContactSearch {
  id: string
  job_id: number | null
  status: "running" | "done" | "failed"
  progress: string | null
  error: string | null
  result: ContactResult | null
}

export interface SearchInput {
  job_id?: number
  url?: string
  text?: string
  company?: string
  title?: string
  domain?: string
}

export interface Draft {
  outreach_id: number
  to: string
  status: EmailStatus
  subject: string
  body: string
  /** "kept": the draft this person already had, with their edits. */
  source: "ai" | "template" | "kept"
  warnings: string[]
  kind: "first" | "follow_up"
  gmail_url: string
  reminder: string
  /** Why Applyr can't send it itself; null when it can. */
  send_block: string | null
  /** The saved job it is about, if any. */
  job_id?: number | null
}

export async function startContactSearch(input: SearchInput): Promise<{ id: string }> {
  const { data } = await client.post("/api/contact-searches", input, { timeout: 60000 })
  return data
}

export async function getContactSearch(id: string): Promise<ContactSearch> {
  const { data } = await client.get(`/api/contact-searches/${id}`)
  return data
}

export async function latestContactSearch(jobId: number): Promise<ContactSearch | null> {
  const { data } = await client.get(`/api/jobs/${jobId}/contact-search`)
  return data.search ?? null
}

/** The draft already there for this contact, or a new one; `again` always writes a new one. */
export async function createDraft(contactId: number, again = false): Promise<Draft> {
  const { data } = await client.post(`/api/contacts/${contactId}/draft`, { again }, { timeout: 60000 })
  return data
}

export async function fetchContactQueue(): Promise<QueuedContact[]> {
  const { data } = await client.get("/api/contact-queue")
  return data.searches || []
}

export async function sendOutreach(id: number, mail: { subject: string; body: string }): Promise<{ to: string; attached: string }> {
  const { data } = await client.post(`/api/outreach/${id}/send`, mail, { timeout: 90000 })
  return data
}

export async function updateOutreach(
  id: number,
  fields: { subject?: string; body?: string; state?: "draft" | "opened" | "sent" | "replied" | "bounced" },
): Promise<{ gmail_url: string; state: string }> {
  const { data } = await client.patch(`/api/outreach/${id}`, fields)
  return data
}

/** Save a draft while the page is closing. */
export function keepOnLeaving(id: number, { subject, body }: { subject: string; body: string }): void {
  void fetch(client.getUri({ url: `/api/outreach/${id}` }), {
    method: "PATCH", keepalive: true, credentials: "include", headers: { "Content-Type": "application/json" }, body: JSON.stringify({ subject, body }),
  }).catch(() => {})
}

export async function reportContact(id: number, what: "person" | "address"): Promise<void> {
  await client.post(`/api/contacts/${id}/report`, { what })
}

export function apiError(e: unknown, fallback: string): string {
  const err = e as { response?: { status?: number; data?: { error?: string } } }
  if (err?.response?.status === 401) return "Sign in to find contacts."
  return err?.response?.data?.error || fallback
}
