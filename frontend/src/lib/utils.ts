import { clsx, type ClassValue } from "clsx"
import { twMerge } from "tailwind-merge"

export function cn(...inputs: ClassValue[]) {
  return twMerge(clsx(inputs))
}

export function formatDate(dateStr: string | null | undefined): string {
  if (!dateStr) return "—"
  try {
    return new Date(dateStr).toLocaleDateString("en-US", {
      month: "short",
      day: "numeric",
      year: "numeric",
    })
  } catch {
    return dateStr
  }
}

/** "30 Dec", in the viewer's own time zone. */
export function shortDate(iso: string): string {
  return new Date(iso).toLocaleDateString("en-GB", { day: "numeric", month: "short" })
}

export function formatRelativeTime(dateStr: string | null | undefined): string {
  if (!dateStr) return ""
  try {
    const date = new Date(dateStr)
    const now = new Date()
    const diffMs = now.getTime() - date.getTime()
    const diffMin = Math.floor(diffMs / 60000)
    const diffHr = Math.floor(diffMs / 3600000)
    const diffDay = Math.floor(diffMs / 86400000)

    if (diffMin < 1) return "Just now"
    if (diffMin < 60) return `${diffMin}m ago`
    if (diffHr < 24) return `${diffHr}h ago`
    if (diffDay < 7) return `${diffDay}d ago`
    return formatDate(dateStr)
  } catch {
    return ""
  }
}

export function scoreColor(score: number): string {
  if (score >= 70) return "text-green"
  if (score >= 50) return "text-amber"
  return "text-red"
}

export function scoreBgColor(score: number): string {
  if (score >= 70) return "bg-green-bg"
  if (score >= 50) return "bg-amber-bg"
  return "bg-red-bg"
}

export function scoreLabel(score: number): string {
  if (score >= 70) return "Great Match"
  if (score >= 50) return "Good Match"
  return "Lower Match"
}

export function statusLabel(status: string): string {
  const map: Record<string, string> = {
    sent: "Applied",
    draft: "Drafted",
    ready: "Ready",
    skipped: "Skipped",
    found: "Found",
    failed: "Failed",
    pending: "Pending",
  }
  return map[status?.toLowerCase()] || status || "Unknown"
}

export function statusColor(status: string): string {
  const map: Record<string, string> = {
    sent: "bg-green-bg text-green",
    draft: "bg-accent-bg text-accent-sub",
    ready: "bg-amber-bg text-amber",
    skipped: "bg-surface text-text-muted",
    found: "bg-blue-bg text-blue",
    failed: "bg-red-bg text-red",
    pending: "bg-surface text-text-muted",
  }
  return map[status?.toLowerCase()] || "bg-surface text-text-muted"
}

export function sanitizeCompany(company: string | null | undefined): string {
  if (!company || /^(none|null|n\/a|unknown|unknown company|company not found|company not extracted|company not provided|company unavailable)$/i.test(String(company).trim())) {
    return "Company unknown"
  }
  return String(company).trim()
}

export function truncate(str: string, maxLen: number): string {
  if (!str || str.length <= maxLen) return str || ""
  return str.slice(0, maxLen) + "…"
}

/** The reason the server gave for a failed request, or the best we have. */
export function errorReason(err: unknown): string {
  const e = err as { response?: { status?: number; data?: { error?: string } }; code?: string; message?: string } | null
  const said = e?.response?.data?.error
  if (said && said !== "Internal server error") return said
  if (e?.response?.status === 429) return "That's too many tries in a short time. Wait a few minutes and try again."
  if (e?.response) return "Applyr had a problem. Please try again in a minute."
  if (e?.code === "ECONNABORTED") return "It took too long. Please try again."
  if (e?.code === "ERR_NETWORK") return "Applyr can't be reached. Check your internet and try again."
  return e?.message || "Something went wrong. Please try again."
}
