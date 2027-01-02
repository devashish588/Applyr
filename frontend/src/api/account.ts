import client from "./client"

export async function askForPassword(email: string): Promise<{ how: "email" | "owner" }> {
  return (await client.post("/api/auth/forgot", { email })).data
}
/** Google has just confirmed this browser's address. */
export async function fetchVouched(): Promise<boolean> {
  return !!(await client.get("/api/auth/reset")).data.vouched
}
export async function setNewPassword(password: string, token: string): Promise<void> {
  await client.post("/api/auth/reset", { password, token })
}
export async function changePassword(old: string, next: string): Promise<void> {
  await client.post("/api/user/password", { old, new: next })
}
export async function deleteAccount(email: string): Promise<void> {
  await client.delete("/api/user/account", { data: { email } })
}

export interface PasswordRequest { user_id: number; email: string; asked_at: string }
export async function fetchPasswordRequests(): Promise<PasswordRequest[]> {
  return (await client.get("/api/password-requests")).data.requests || []
}
export async function makePasswordLink(userId: number): Promise<{ email: string; link: string }> {
  return (await client.post("/api/password-requests", { user_id: userId })).data
}
