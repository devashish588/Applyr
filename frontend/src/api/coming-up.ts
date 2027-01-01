import client from "./client"

export interface ComingUp {
  interviews: { id: number; stage: string; scheduled_at: string; application_id: number; title: string; company: string }[]
  walk_ins: { id: number; title: string; company: string; location: string | null; on: string; until: string }[]
}

export async function fetchComingUp(): Promise<ComingUp> {
  const { data } = await client.get("/api/coming-up")
  return data
}
