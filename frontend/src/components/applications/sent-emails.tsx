import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { ChevronDown } from "lucide-react"
import { Link } from "react-router-dom"
import { updateOutreach } from "@/api/contacts"
import { fetchSentEmails, type SentEmail } from "@/api/sent-emails"
import { Button } from "@/components/ui/button"
import { LoadError } from "@/components/ui/load-error"
import { dayAndTime } from "@/lib/dates"
import { cn, sanitizeCompany } from "@/lib/utils"

const STATE = {
  sent: { label: "No reply yet", cls: "text-text-secondary" },
  replied: { label: "Replied", cls: "text-green" },
  bounced: { label: "Didn't arrive", cls: "text-coral" },
}

/** Who you wrote to, what you said and whether they answered. For one job, or all of them. */
export function SentEmails({ jobId }: { jobId?: number }) {
  const { data, isLoading, isError, refetch } = useQuery({ queryKey: ["sent-emails", jobId ?? "all"], queryFn: () => fetchSentEmails(jobId) })
  if (isLoading) return <p role="status" className="text-[13px] text-text-secondary">Looking up your emails…</p>
  if (isError) return <LoadError what="your sent emails" onRetry={() => refetch()} />
  if (!data?.length) return (
    <p className="text-[13px] text-text-secondary">
      {jobId ? "You haven't emailed anyone about this job yet." : <>Nothing sent yet. People to write to are on <Link to="/network" className="text-accent-sub hover:underline">Contacts</Link>.</>}
    </p>
  )
  return <ul className="divide-y divide-border">{data.map((m) => <Row key={`${m.kind}${m.id}`} mail={m} showJob={!jobId} />)}</ul>
}

function Row({ mail: m, showJob }: { mail: SentEmail; showJob: boolean }) {
  const qc = useQueryClient()
  const mark = useMutation({
    mutationFn: (state: "sent" | "replied") => updateOutreach(m.id, { state }),
    meta: { failed: "change that email" },
    onSuccess: () => { for (const k of ["sent-emails", "followups", "today"]) qc.invalidateQueries({ queryKey: [k] }) },
  })
  const about = [m.title, sanitizeCompany(m.company)].filter(Boolean).join(" at ")
  return (
    <li className="py-3 first:pt-0 last:pb-0">
      <details className="group">
        <summary className="flex cursor-pointer list-none items-start justify-between gap-3">
          <span className="min-w-0">
            <span className="block break-words text-[13px] font-medium">{m.name || m.to_email || "The address in the post"}</span>
            {showJob && about && <span className="block truncate text-[12px] text-text-secondary">{about}</span>}
            <span className="block text-[12px] text-text-secondary">{dayAndTime(m.at)} · <span className={STATE[m.state].cls}>{STATE[m.state].label}</span></span>
          </span>
          <ChevronDown className="mt-1 h-4 w-4 shrink-0 text-text-secondary transition group-open:rotate-180" aria-hidden />
        </summary>
        <div className="mt-3 space-y-2 rounded-lg border border-border bg-bg p-3 text-[13px]">
          {m.to_email && <p className="break-all text-text-secondary">To {m.to_email}</p>}
          <p className="font-medium">{m.subject || "No subject"}</p>
          <p className="whitespace-pre-wrap break-words text-text-secondary">{m.body || "The text wasn't kept."}</p>
        </div>
      </details>
      <div className={cn("mt-2 flex flex-wrap gap-2")}>
        {m.kind === "contact" && m.state === "sent" && <Button size="sm" variant="secondary" disabled={mark.isPending} onClick={() => mark.mutate("replied")}>They replied</Button>}
        {m.kind === "contact" && m.state === "replied" && <Button size="sm" variant="ghost" disabled={mark.isPending} onClick={() => mark.mutate("sent")}>Undo: no reply yet</Button>}
        {showJob && m.job_id && <Link to={`/jobs/${m.job_id}`} className="inline-flex h-8 items-center px-2 text-[12px] text-accent-sub hover:underline">Open the job</Link>}
      </div>
    </li>
  )
}
