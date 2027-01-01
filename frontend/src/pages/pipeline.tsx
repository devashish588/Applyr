import { Link } from "react-router-dom"
import { Loader2, Rocket, Search } from "lucide-react"
import { useQuery } from "@tanstack/react-query"
import { Topbar } from "@/components/layout/topbar"
import { Button } from "@/components/ui"
import { LoadError } from "@/components/ui/load-error"
import { LatestRunCard } from "@/components/sources/latest-run-card"
import { fetchDiversity } from "@/api/job_sources"
import { usePipeline } from "@/hooks/use-pipeline"

/** Where jobs come from: start a run, follow the one in progress, and see what the last one read. */
export default function PipelinePage({ embedded = false }: { embedded?: boolean }) {
  const { isRunning, runId, currentMsg, currentPct, start } = usePipeline()
  const sites = useQuery({ queryKey: ["diversity"], queryFn: fetchDiversity })
  const bySite: { source: string; count: number; pct: number }[] = sites.data?.diversity ?? []

  return (
    <>
      {!embedded && <Topbar parent={{ to: "/discover", label: "Jobs" }} title="Sources and runs" icon={<Rocket className="h-4 w-4 text-text-muted" />} />}
      <div className="w-full min-w-0 flex-1 overflow-y-auto p-4 sm:p-6">
        <div className="mx-auto max-w-4xl space-y-6">
          <div className="flex flex-wrap items-center justify-between gap-3">
            <div className="min-w-0">
              <h2 className="text-[16px] font-semibold tracking-tight">Find new jobs</h2>
              <p className="truncate text-[13px] text-text-secondary">
                {isRunning ? `${currentPct}% · ${currentMsg}` : "Reads job sites and company pages, then keeps the jobs that fit you."}
              </p>
            </div>
            {isRunning && runId ? (
              <Link to={`/pipeline/${runId}`} className="inline-flex items-center gap-2 rounded-lg border border-border px-3 py-2 text-[13px] font-medium hover:border-border-hover">
                <Loader2 className="h-3.5 w-3.5 animate-spin text-accent-sub" aria-hidden /> Watch live
              </Link>
            ) : (
              <Button size="sm" onClick={start} disabled={isRunning} className="gap-1.5"><Search className="h-3.5 w-3.5" aria-hidden />{isRunning ? "Starting…" : "Run Discovery"}</Button>
            )}
          </div>

          <LatestRunCard />

          <section aria-labelledby="sites-title" className="rounded-xl border border-border bg-bg-secondary p-5">
            <h2 id="sites-title" className="text-sm font-semibold">Where your jobs are from</h2>
            {sites.isLoading ? <p role="status" className="mt-2 text-[13px] text-text-secondary">Counting…</p>
              : sites.isError ? <LoadError what="the list of sites" onRetry={() => sites.refetch()} />
              : bySite.length === 0 ? <p className="mt-2 text-[13px] text-text-secondary">No jobs yet.</p> : (
                <ul className="mt-3 space-y-1.5 text-[13px]">
                  {bySite.slice(0, 10).map((s) => (
                    <li key={s.source} className="flex justify-between gap-3">
                      <span className="truncate text-text-secondary">{s.source}</span>
                      <span className="shrink-0 tabular-nums">{s.count.toLocaleString()} ({s.pct}%)</span>
                    </li>
                  ))}
                </ul>
              )}
          </section>
        </div>
      </div>
    </>
  )
}
