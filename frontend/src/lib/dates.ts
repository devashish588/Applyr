/** "Sat 2 Jan, 4:30 pm" in the reader's own time zone; "" for nothing or nonsense. A date alone has no time. */
export function dayAndTime(value?: string | null): string {
  if (!value) return ""
  const alone = /^\d{4}-\d\d-\d\d$/.test(value)
  const d = new Date(alone ? `${value}T00:00:00` : value)
  if (Number.isNaN(d.getTime())) return ""
  const year = d.getFullYear() === new Date().getFullYear() ? {} : { year: "numeric" as const }
  const day = d.toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short", ...year })
  return alone ? day : `${day}, ${d.toLocaleTimeString("en-IN", { hour: "numeric", minute: "2-digit" })}`
}

export function ago(value?: string | null): string {
  if (!value) return ""
  const days = Math.floor((Date.now() - new Date(value).getTime()) / 86_400_000)
  return days <= 0 ? "today" : days === 1 ? "yesterday" : `${days} days ago`
}

/** A calendar file for one hour from `at`, for a phone's or computer's own calendar. */
export function calendarFile(at: string, title: string, notes = ""): string {
  const stamp = (d: Date) => d.toISOString().replace(/[-:]/g, "").replace(/\.\d+/, "")
  const text = (s: string) => s.replace(/([\\;,])/g, "\\$1").replace(/\r?\n/g, "\\n")
  const from = new Date(at)
  return ["BEGIN:VCALENDAR", "VERSION:2.0", "PRODID:-//Applyr//EN", "BEGIN:VEVENT", `UID:${stamp(from)}-${title.length}@applyr`, `DTSTAMP:${stamp(new Date())}`,
    `DTSTART:${stamp(from)}`, `DTEND:${stamp(new Date(from.getTime() + 3_600_000))}`, `SUMMARY:${text(title)}`, `DESCRIPTION:${text(notes)}`,
    "BEGIN:VALARM", "TRIGGER:-PT1H", "ACTION:DISPLAY", `DESCRIPTION:${text(title)}`, "END:VALARM", "END:VEVENT", "END:VCALENDAR"].join("\r\n")
}
