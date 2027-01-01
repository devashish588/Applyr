import client from "./client"
import type { AuthStatus } from "@/types/api"

export function loginUrl(): string {
  const base = (import.meta.env.VITE_API_URL || "").replace(/\/$/, "")
  return `${base}/api/auth/login`
}

export async function fetchMe(): Promise<AuthStatus> {
  const { data } = await client.get("/api/auth/me")
  return data
}

export async function emailSignIn(what: "login" | "register", form: { name: string; email: string; password: string }): Promise<void> {
  // The free server can take a minute to wake.
  await client.post(`/api/auth/email/${what}`, form, { timeout: 90000 })
}

export async function logout(): Promise<void> {
  await client.post("/api/auth/logout")
}
