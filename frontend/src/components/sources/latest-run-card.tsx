import type { ReactNode } from "react"
import { useQuery } from "@tanstack/react-query"
import { AlertTriangle } from "lucide-react"
import { fetchLatestRun } from "@/api/job_sources"
import { shortDate } from "@/lib/utils"
import { LoadError } from "@/components/ui/load-error"
import { Skeleton } from "@/components/ui/skeleton"

function when(iso: string): string {
  const d = new Date(iso)
  const day = d.toDateString() === new Date().toDateString() ? "today" : shortDate(iso)
  return `${day} ${d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" })}`
}

function More({ title, children }: { title: string; children: ReactNode }) {
  return (
    <details className="text-xs text-text-muted">
      <summary className="cursor-pointer select-none hover:text-text-primary">{title}</summary>
      <div className="mt-2 max-h-[240px] overflow-y-auto rounded-lg border border-border/40 p-3 text-[11px] leading-relaxed">{children}</div>
    </details>
  )
}

/** What the latest discovery run read, and what it did not and why. */
export function LatestRunCard() {
  const { data, isLoading, isError, refetch } = useQuery({ queryKey: ["latest-run"], queryFn: fetchLatestRun })

  if (isLoading) return <div className="rounded-xl border border-border bg-bg-secondary p-5"><Skeleton lines={4} /></div>
  if (isError || !data) return <div className="rounded-xl border border-border bg-bg-secondary p-5"><LoadError what="the latest run" onRetry={() => refetch()} /></div>

  const { run, counts: n, warnings } = data
  const end = run?.finished_at || run?.started_at
  return (
    <section aria-label="Latest run" className="mb-6 space-y-4 rounded-xl border border-border bg-bg-secondary p-5">
      {warnings.map((w) => (
        <p key={w.code} role="status" className="flex items-start gap-2 rounded-lg border border-amber/20 bg-amber/[0.04] px-3 py-2 text-xs text-text-primary">
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0 text-amber" />
          <span>{w.text}{w.at && ` (started ${when(w.at)})`}.</span>
        </p>
      ))}

      {run ? (
        <p className="text-sm text-text-primary">
          <span className="font-semibold">Last run{end && `: ${when(end)}`}</span>
          <span className="text-text-muted"> · {n.tried} tried · {n.read} read · {n.skipped} skipped · {n.failed} failed</span>
        </p>
      ) : (
        <p className="text-sm text-text-muted">No discovery run has been saved yet.</p>
      )}

      {run && (n.failed + n.skipped > 0 ? (
        <div className="space-y-2">
          <h3 className="text-xs font-medium text-text-primary">Not scraped</h3>
          <ul className="divide-y divide-border/40 text-xs">
            {data.failed.map((s) => (
              <li key={s.id} className="flex flex-col gap-0.5 py-2 sm:flex-row sm:items-baseline sm:gap-4">
                <span className="font-medium text-text-primary sm:w-52 sm:shrink-0">{s.name}</span>
                <span className="flex-1 text-text-muted">
                  {s.reason}
                  {s.backup && <span className="block text-[11px] text-text-faint">{s.backup}</span>}
                </span>
                <span className="shrink-0 text-[11px] text-text-faint">
                  {s.last_worked ? `last worked ${shortDate(s.last_worked)}` : "has not worked yet"}
                </span>
              </li>
            ))}
            {data.skipped.map((g) => (
              <li key={g.reason} className="flex flex-col gap-0.5 py-2 sm:flex-row sm:items-baseline sm:gap-4">
                <span className="font-medium text-text-primary sm:w-52 sm:shrink-0">{g.count} skipped on purpose</span>
                <span className="flex-1 text-text-muted">{g.reason}<span className="block text-[11px] text-text-faint">{g.names.join(", ")}</span></span>
              </li>
            ))}
          </ul>
        </div>
      ) : <p className="text-xs text-text-muted">Every source that was tried was read.</p>)}

      <div className="space-y-2">
        {n.read > 0 && <More title={`${n.read} read`}>
          {data.read.map((s) => <div key={s.id}>{s.name}<span className="text-text-faint"> · {s.jobs ? `${s.jobs} matching ${s.jobs === 1 ? "job" : "jobs"}` : "nothing matching"}</span></div>)}
        </More>}
        {n.off > 0 && <More title={`${n.off} switched off`}>
          {data.off.map((s) => <div key={s.id}>{s.name}{s.never_run && <span className="text-text-faint"> · never run</span>}</div>)}
        </More>}
        {run && n.not_in_run > 0 && <More title={`${n.not_in_run} not in this run`}>
          {data.not_in_run.map((s) => <div key={s.id}>{s.name}</div>)}
        </More>}
      </div>
    </section>
  )
}
