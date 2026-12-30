import { shortDate } from "@/lib/utils"
import type { FoundOn as FoundOnValue } from "@/types/api"

/** "Found on Databricks careers page · 30 Dec · +2 more" */
export function FoundOn({ value, link = false }: { value?: FoundOnValue | null; link?: boolean }) {
  if (!value) return null
  return (
    <span className="min-w-0 whitespace-normal">
      Found on{" "}
      {link && value.url ? (
        <a href={value.url} target="_blank" rel="noopener noreferrer" className="text-accent-sub hover:underline">{value.name}</a>
      ) : value.name}
      {value.through_search && " through web search"}
      {value.first_seen && ` · ${shortDate(value.first_seen)}`}
      {value.others > 0 && ` · +${value.others} more`}
    </span>
  )
}
