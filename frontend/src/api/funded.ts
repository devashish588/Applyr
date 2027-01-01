import client from "./client"

export type FundedHours = 24 | 48 | 168

export interface FundedRound {
  id: number
  company: string
  /** As the news states it; null when it gives none. */
  amount: string | null
  round: string | null
  investors: string | null
  city: string | null
  sector: string | null
  founders: string[]
  announced_at: string
  sources: { name: string; url: string }[]
  /** Its open jobs already in Applyr, the ones that fit first. */
  roles: { id: number; title: string; location: string | null; fits: boolean }[]
  /** A contact search this person already made for it. */
  search_id: string | null
}

export interface FundedList {
  rounds: FundedRound[]
  counts: Record<string, number>
  /** News sites that couldn't be read just now. */
  not_read: string[]
}

export async function fetchFunded(hours: FundedHours): Promise<FundedList> {
  const { data } = await client.get("/api/funded", { params: { hours }, timeout: 90000 })
  return data
}

export async function findFundedContact(id: number, domain?: string): Promise<{ id: string }> {
  const { data } = await client.post(`/api/funded/${id}/contact`, { domain })
  return data
}
