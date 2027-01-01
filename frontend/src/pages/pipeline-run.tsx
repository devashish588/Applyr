import { useEffect, useRef, useState } from "react"
import { Link, useParams } from "react-router-dom"
import { useQuery } from "@tanstack/react-query"
import { Check, Loader2, Rocket } from "lucide-react"
import { Topbar } from "@/components/layout/topbar"
import { Button, Badge } from "@/components/ui"
import { LoadError } from "@/components/ui/load-error"
import { fetchRunProgress } from "@/api/pipeline"
import { useDashboard } from "@/hooks/use-dashboard"
import { usePipeline } from "@/hooks/use-pipeline"
import { useElapsed } from "@/hooks/use-run-watcher"
import { RUN_STAGES, clock, stageReached } from "@/lib/run-stages"
import { usePipelineStore } from "@/store/pipeline-store"
import { cn } from "@/lib/utils"
import type { PipelineEvent } from "@/types/api"

const time = (iso?: string) => (iso ? new Date(iso).toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit", second: "2-digit" }) : "")

/** One discovery run: what it is doing now, step by step, and how it ended. */
export default function PipelineRunPage() {
  const { runId = "" } = useParams()
  const store = usePipelineStore()
  const { start, isRunning: anyRunning } = usePipeline()
  const followed = store.runId === runId
  const library = useDashboard().analytics?.total_jobs
  // The run in progress is in the store, kept fresh for every page. Any other is read once from its saved log.
  const saved = useQuery({ queryKey: ["run", runId], queryFn: () => fetchRunProgress(runId, 0), enabled: !followed && !!runId,
    refetchInterval: (q) => (q.state.data?.run?.running ? 2500 : false) })

  const events: PipelineEvent[] = followed ? store.events
    : [...(saved.data?.events ?? []), ...(saved.data?.final ? [saved.data.final] : [])]
  const isRunning = followed ? store.isRunning : !!saved.data?.run?.running
  const end = isRunning ? undefined : events.find((e) => ["done", "error", "blocked"].includes(e.step))
  const pct = end?.step === "done" ? 100 : followed ? store.currentPct : events.reduce((top, e) => Math.max(top, e.pct || 0), 0)
  const elapsed = useElapsed(store.startedAt, followed && isRunning)
  const stage = end?.step === "done" ? RUN_STAGES.length : stageReached(events)
  const now = events[events.length - 1]

  // Keep the newest step in view, unless the person scrolled up to read.
  const logRef = useRef<HTMLDivElement>(null)
  const [pinned, setPinned] = useState(true)
  useEffect(() => {
    if (pinned && logRef.current) logRef.current.scrollTop = logRef.current.scrollHeight
  }, [events.length, pinned])

  const results = end?.results ?? {}
  const figure = (key: string) => (typeof results[key] === "number" ? (results[key] as number) : null)
  const figures = [
    { label: "Jobs read", value: figure("jobs_found") },
    { label: "Already known", value: figure("jobs_duplicate") },
    { label: "New", value: figure("jobs_inserted") },
    { label: "New ones for you", value: figure("jobs_saved_unscored") },
    { label: "Good fits", value: figure("good_matches") },
    { label: "Contacts found", value: figure("contacts_found") },
  ].filter((f) => f.value !== null)

  return (
    <>
      <Topbar parent={{ to: "/discover?tab=sources", label: "Sources and runs" }} title="Run" icon={<Rocket className="h-4 w-4 text-text-muted" />} />
      <div className="flex-1 overflow-y-auto p-4 sm:p-6">
        <div className="mx-auto max-w-4xl space-y-5">
          {!followed && saved.isLoading ? (
            <p role="status" className="text-[13px] text-text-secondary">Loading this run…</p>
          ) : !followed && saved.isError ? (
            <LoadError what="this run" onRetry={() => saved.refetch()} />
          ) : !followed && !saved.data?.run ? (
            <p className="text-[13px] text-text-secondary">This run wasn't found.</p>
          ) : (
            <>
              <section className="rounded-xl border border-border bg-surface p-5">
                <div className="flex flex-wrap items-center justify-between gap-3">
                  <h1 className="text-[16px] font-semibold tracking-tight">
                    {isRunning ? "Looking for jobs" : end?.step === "done" ? "Discovery finished" : end ? "Discovery stopped" : "Discovery run"}
                  </h1>
                  {isRunning ? (
                    <span className="flex items-center gap-2 font-mono text-[12px] tabular-nums text-text-secondary">
                      <Loader2 className="h-3.5 w-3.5 animate-spin text-accent-sub" aria-hidden /> {pct}%{followed && ` · ${clock(elapsed)}`}
                    </span>
                  ) : <Badge variant={end?.step === "done" ? "green" : "amber"}>{end?.step === "done" ? "Done" : "Stopped"}</Badge>}
                </div>
                <p role="status" className="mt-1 text-[13px] text-text-secondary">
                  {end ? end.msg : isRunning ? `Usually 5 to 20 minutes. You can use other pages meanwhile${followed && !store.scheduled ? ", but keep Applyr open in a tab until it finishes" : "; this keeps going even if you close Applyr"}.` : ""}
                </p>
                {followed && isRunning && store.unreachable && (
                  <p role="alert" className="mt-2 text-[13px] text-amber">Can't reach the server just now. Trying again every few seconds.</p>
                )}
                <div role="progressbar" aria-label="Discovery progress" aria-valuenow={pct} aria-valuemin={0} aria-valuemax={100}
                  className="mt-4 h-1.5 overflow-hidden rounded-full bg-white/[0.06]">
                  <div className={cn("h-full rounded-full transition-[width] duration-700", end && end.step !== "done" ? "bg-amber" : end ? "bg-green" : "bg-accent")} style={{ width: `${Math.max(2, pct)}%` }} />
                </div>
                <ol className="mt-4 grid gap-2 sm:grid-cols-2">
                  {RUN_STAGES.map((label, i) => {
                    const done = i < stage, here = isRunning && i === Math.max(0, stage)
                    return (
                      <li key={label} className={cn("flex items-center gap-2 text-[13px]", done || here ? "text-text-primary" : "text-text-secondary")}>
                        {done ? <Check className="h-3.5 w-3.5 text-green" aria-hidden /> : here ? <Loader2 className="h-3.5 w-3.5 animate-spin text-accent-sub" aria-hidden />
                          : <span className="mx-1 h-1.5 w-1.5 rounded-full bg-border-strong" aria-hidden />}
                        {label}<span className="sr-only">{done ? " (done)" : here ? " (now)" : " (not yet)"}</span>
                      </li>
                    )
                  })}
                </ol>
                {figures.length > 0 && (
                  <div className="mt-5 border-t border-border pt-4">
                  <h2 className="mb-2 text-[13px] font-medium">This run</h2>
                  <dl className="flex flex-wrap gap-x-8 gap-y-3">
                    {figures.map((f) => (
                      <div key={f.label}>
                        <dt className="text-[12px] text-text-secondary">{f.label}</dt>
                        <dd className="text-[20px] font-semibold tabular-nums">{f.value!.toLocaleString()}</dd>
                      </div>
                    ))}
                  </dl>
                  {library != null && <p className="mt-3 text-[12px] text-text-secondary">Job Library: {library.toLocaleString()} jobs in total, from every run.</p>}
                  </div>
                )}
                {end && (
                  <div className="mt-5 flex flex-wrap gap-2">
                    {end.step === "blocked" ? <Link to="/resume"><Button size="sm">Check your resume</Button></Link>
                      : <Link to="/discover"><Button size="sm">See jobs</Button></Link>}
                    <Button size="sm" variant="secondary" onClick={start} disabled={anyRunning}>Run again</Button>
                  </div>
                )}
              </section>

              <section aria-label="Step by step" className="overflow-hidden rounded-xl border border-border bg-black/40">
                <h2 className="flex items-center justify-between border-b border-border bg-white/[0.02] px-4 py-3 text-[13px] font-medium">
                  Step by step <span className="text-[12px] font-normal text-text-secondary">{events.length} {events.length === 1 ? "step" : "steps"}</span>
                </h2>
                <div ref={logRef} tabIndex={0} onScroll={(e) => { const el = e.currentTarget; setPinned(el.scrollHeight - el.scrollTop - el.clientHeight < 40) }}
                  className="h-[45vh] min-h-[260px] overflow-y-auto p-4 font-mono text-[12px] leading-relaxed">
                  {events.length === 0 && <p className="text-text-secondary">{isRunning ? "Getting ready…" : "This run saved no steps."}</p>}
                  {events.map((e, i) => (
                    <div key={e.id ?? `x${i}`} className="flex gap-3">
                      <span className="shrink-0 tabular-nums text-text-muted">{time(e.timestamp)}</span>
                      <span className={cn("min-w-0 break-words", ["error", "blocked"].includes(e.step) ? "text-red" : e.status === "error" ? "text-amber"
                        : e.step === "done" ? "text-green" : isRunning && e === now ? "text-text-primary" : "text-text-secondary")}>{e.msg}</span>
                    </div>
                  ))}
                  {isRunning && events.length > 0 && <div className="mt-1 h-3.5 w-2 animate-pulse bg-accent-sub" aria-hidden />}
                </div>
              </section>
            </>
          )}
        </div>
      </div>
    </>
  )
}
