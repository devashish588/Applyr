import { useState } from "react"
import { Link, useLocation } from "react-router-dom"
import { AlertTriangle, CheckCircle2, Loader2, X } from "lucide-react"
import { useElapsed } from "@/hooks/use-run-watcher"
import { RUN_STAGES, clock, stageReached } from "@/lib/run-stages"
import { usePipelineStore } from "@/store/pipeline-store"

/** On every page: that discovery is working, what it is doing now, and how it ended. */
export function RunBanner() {
  const s = usePipelineStore()
  const { pathname } = useLocation()
  const [closed, setClosed] = useState<string | null>(null)
  const elapsed = useElapsed(s.startedAt, s.isRunning)
  const last = s.events[s.events.length - 1]

  if (s.isStarting) {
    return (
      <Strip tone="accent" icon={<Loader2 className="h-4 w-4 animate-spin text-accent-sub" aria-hidden />}>
        <p role="status" className="text-[13px] text-text-primary">
          Starting discovery. <span className="text-text-secondary">If the server was asleep, this can take up to a minute.</span>
        </p>
      </Strip>
    )
  }
  if (s.runId && pathname === `/pipeline/${s.runId}`) return null // that page shows all of this

  if (s.isRunning) {
    const stage = Math.max(0, stageReached(s.events))
    return (
      <Strip tone="accent" icon={<Loader2 className="h-4 w-4 animate-spin text-accent-sub" aria-hidden />}
        action={<Link to={`/pipeline/${s.runId}`} className="shrink-0 rounded-lg border border-border px-3 py-1.5 text-[12px] font-medium text-text-primary hover:border-border-hover">Watch live</Link>}>
        <p className="flex flex-wrap items-baseline gap-x-2 text-[13px] text-text-primary">
          <span role="status">{s.scheduled ? "Scheduled discovery" : "Discovery"}: {RUN_STAGES[stage].toLowerCase()}</span>
          <span className="font-mono text-[11px] tabular-nums text-text-secondary">{s.currentPct}% · {clock(elapsed)}</span>
        </p>
        <p className={`truncate text-[12px] ${s.unreachable ? "text-amber" : "text-text-secondary"}`}>{s.unreachable ? "Can't reach the server just now. Trying again every few seconds." : s.currentMsg}</p>
        <div role="progressbar" aria-label="Discovery progress" aria-valuenow={s.currentPct} aria-valuemin={0} aria-valuemax={100}
          className="mt-1.5 h-1 overflow-hidden rounded-full bg-white/[0.06]">
          <div className="h-full rounded-full bg-accent transition-[width] duration-700" style={{ width: `${Math.max(2, s.currentPct)}%` }} />
        </div>
      </Strip>
    )
  }

  if (!last || !["done", "error", "blocked", "busy"].includes(last.step)) return null
  const key = `${s.runId}:${last.step}:${last.msg}`
  if (closed === key) return null
  const ok = last.step === "done"
  return (
    <Strip tone={ok ? "green" : "amber"}
      icon={ok ? <CheckCircle2 className="h-4 w-4 text-green" aria-hidden /> : <AlertTriangle className="h-4 w-4 text-amber" aria-hidden />}
      action={
        <>
          {ok && <Link to="/discover" onClick={() => setClosed(key)} className="shrink-0 rounded-lg border border-border px-3 py-1.5 text-[12px] font-medium text-text-primary hover:border-border-hover">See jobs</Link>}
          <button type="button" aria-label="Close" onClick={() => setClosed(key)} className="shrink-0 rounded-lg p-2 text-text-secondary hover:bg-white/[0.04] hover:text-text-primary"><X className="h-3.5 w-3.5" aria-hidden /></button>
        </>
      }>
      <p role="status" className="text-[13px] text-text-primary">{last.msg}</p>
    </Strip>
  )
}

const TONES = { accent: "border-accent/20 bg-accent/[0.06]", green: "border-green/20 bg-green/[0.05]", amber: "border-amber/20 bg-amber/[0.05]" }

function Strip({ tone, icon, action, children }: { tone: keyof typeof TONES; icon: React.ReactNode; action?: React.ReactNode; children: React.ReactNode }) {
  return (
    <div className={`flex shrink-0 items-center gap-3 border-b px-4 py-2.5 sm:px-6 ${TONES[tone]}`}>
      <span className="shrink-0">{icon}</span>
      <div className="min-w-0 flex-1">{children}</div>
      {action}
    </div>
  )
}
