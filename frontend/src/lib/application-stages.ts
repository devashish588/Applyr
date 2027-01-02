import type { BoardColumn } from "@/api/applications"

export const STAGES: { key: BoardColumn; label: string }[] = [
  { key: "saved", label: "Saved" },
  { key: "applied", label: "Applied" },
  { key: "interview", label: "Interview" },
  { key: "offer", label: "Offer" },
  { key: "closed", label: "Closed" },
]
export const stageLabel = (key: string) => STAGES.find((s) => s.key === key)?.label ?? key

/** How it can end, from where it is now. */
export function endings(from: BoardColumn): { value: string; label: string }[] {
  if (from === "saved") return [{ value: "WITHDRAWN", label: "I decided not to apply" }, { value: "EXPIRED", label: "The job closed before I applied" }]
  return [
    { value: "REJECTED", label: "They said no" },
    { value: "EXPIRED", label: "They never answered" },
    { value: "WITHDRAWN", label: "I withdrew" },
    ...(from === "offer" ? [{ value: "ACCEPTED", label: "I accepted the offer" }, { value: "DECLINED", label: "I declined the offer" }] : []),
  ]
}

export const ENDED: Record<string, string> = {
  REJECTED: "They said no", WITHDRAWN: "You withdrew", EXPIRED: "No answer, or the job closed", ACCEPTED: "You accepted the offer", DECLINED: "You declined the offer",
}

export const ROUNDS: Record<string, string> = {
  PHONE_SCREEN: "Phone call", TECHNICAL: "Technical round", BEHAVIORAL: "HR round", MANAGER: "With the manager", PANEL: "Panel", FINAL: "Final round", OTHER: "Other",
}

const SAID: Record<string, string> = {
  preparing: "Saved", discovered: "Saved", application_started: "Got ready to apply", application_submitted: "Applied", application_recorded_externally: "Applied",
  screening: "They started looking at it", screening_started: "They started looking at it", interview: "Moved to Interview", interview_completed: "Interview done",
  final: "Reached the final round", final_stage_reached: "Reached the final round", offer: "Got an offer", offer_received: "Got an offer", follow_up_sent: "You followed up",
  recruiter_response: "They replied", withdrawn: "You withdrew", application_withdrawn: "You withdrew", expired: "The job closed", resume_generated: "Resume written",
  cover_generated: "Cover letter written",
}

/** One line of history in plain words, or null for what only matters to the program. */
export function historyLine(ev: { event_type: string; payload?: string | null }): string | null {
  let extra: Record<string, unknown> = {}
  try { extra = JSON.parse(ev.payload || "{}") || {} } catch { /* an older one holds a plain word */ }
  if (ev.event_type === "closed") return `Closed: ${ENDED[ev.payload ?? ""]?.toLowerCase() ?? "finished"}`
  if (ev.event_type === "interview_scheduled") return `Interview added: ${ROUNDS[String(extra.stage)] ?? "interview"}`
  if (ev.event_type === "note") {
    if (extra.moved_back_to) return `Moved back to ${stageLabel(String(extra.moved_back_to))}`
    if (extra.interview_cancelled) return `Interview cancelled: ${ROUNDS[String(extra.interview_cancelled)] ?? "interview"}`
    return null
  }
  return SAID[ev.event_type] ?? null
}
