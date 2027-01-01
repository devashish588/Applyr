import client from "./client"

export interface OnboardingDetails {
  name: string
  phone: string
  linkedin: string
  github: string
  portfolio: string
  city: string
  target_roles: string[]
  target_locations: string[]
  remote_ok: boolean
  fulltime_only: boolean
  experience_level: "entry" | "mid" | "senior"
}

export interface Onboarding {
  step: "resume" | "details" | "done"
  /** What was read from the resume; null before one is added. */
  resume: { filename: string; skills: number; experience: number; projects: number; education: number } | null
  details: OnboardingDetails
  ai_ready: boolean
}

export async function fetchOnboarding(): Promise<Onboarding> {
  const { data } = await client.get("/api/onboarding")
  return data
}
