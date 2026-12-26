import { Info } from "lucide-react"
import { cn } from "@/lib/utils"

/**
 * Says where an AI answer comes from. The Copilot and interview insights do no
 * web lookup, so nothing they say about a company is research.
 */
export function AiSourceNote({ grounding, unsourced, className }: {
  grounding?: "job_post" | "general"
  unsourced?: string[]
  className?: string
}) {
  const fromPost = grounding === "job_post"
  return (
    <p className={cn("flex items-start gap-1.5 text-[11px] text-text-faint", className)}>
      <Info className="mt-[1px] h-3 w-3 shrink-0" aria-hidden="true" />
      <span>
        {fromPost
          ? "Based on this job post and general AI knowledge, not researched. Check company facts yourself."
          : "General AI knowledge, not researched. Company facts, pay and tech stacks may be wrong."}
        {unsourced && unsourced.length > 0 && (
          <span className="text-amber"> Not in the job post: {unsourced.join(", ")}.</span>
        )}
      </span>
    </p>
  )
}
