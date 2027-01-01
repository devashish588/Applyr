import client from "./client"

export interface ScheduledAccount {
  /** More than one account uses this Applyr. */
  several: boolean
  /** Scheduled runs use the signed-in account. */
  mine: boolean
  owner: boolean
  /** The address of the account in use; null when it is someone else's and you aren't the owner. */
  account: string | null
  asked: boolean
  chosen: boolean
  requests: { id: number; email: string; has_resume: boolean }[]
}

export type ScheduledAction = { action: "ask" | "withdraw" | "reset" } | { action: "choose"; user_id: number }

export async function fetchScheduledAccount(): Promise<ScheduledAccount> {
  const { data } = await client.get("/api/scheduled-account")
  return data
}

export async function changeScheduledAccount(change: ScheduledAction): Promise<ScheduledAccount> {
  const { data } = await client.post("/api/scheduled-account", change)
  return data
}
