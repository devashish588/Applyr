import client from "./client"

export interface HiringPost {
  kind: "walk_in" | "hiring_post"
  company: string
  role: string
  venue: string
  dates: string[]
  emails: string[]
  phones: string[]
  links: string[]
  asks_money: boolean
  pushy: string[]
}

export interface PastePostResult {
  success: boolean
  listed: boolean
  reasons: string[]
  post: HiringPost
  job_id: number | null
  real_score?: number | null
  error?: string
}

/** PRD R10: Applyr reads a pasted hiring post or walk-in with rules and lists it only if it passes. */
export async function pastePost(text: string, link?: string): Promise<PastePostResult> {
  const { data } = await client.post("/api/jobs/paste-post", { text, link: link || undefined })
  return data
}
