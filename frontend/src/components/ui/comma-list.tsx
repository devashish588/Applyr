import { useState } from "react"

const read = (text: string) => text.split(",").map((s) => s.trim()).filter(Boolean)

/** A list typed as "one, two, three". It keeps the text as typed: a comma or a space at
 *  the end belongs to the next item, and must not vanish while it is being written. */
export function CommaList({ label, value, onChange, className, rows = 1 }: {
  label: string; value: unknown; onChange: (items: string[]) => void; className?: string; rows?: number
}) {
  const items = Array.isArray(value) ? value.map(String) : []
  const [text, setText] = useState(items.join(", "))
  // Changed from outside (Discard, a reload): show that instead.
  const shown = read(text).join("\n") === items.map((s) => s.trim()).filter(Boolean).join("\n") ? text : items.join(", ")
  return (
    <textarea aria-label={label} rows={rows} value={shown} className={className}
      onChange={(e) => { const t = e.target.value.replace(/\n/g, ", "); setText(t); onChange(read(t)) }} />
  )
}
