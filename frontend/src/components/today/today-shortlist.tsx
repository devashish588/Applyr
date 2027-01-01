import { useState } from "react"
import { Link, useNavigate } from "react-router-dom"
import { Bookmark, ExternalLink, EyeOff, RefreshCw, Sparkles, Wand2 } from "lucide-react"
import { useQueryClient } from "@tanstack/react-query"
import { useCreateApplication } from "@/hooks/use-applications"
import { useToday, useRefreshToday } from "@/hooks/use-today"
import { useHideJob } from "@/hooks/use-jobs"
import { cn, sanitizeCompany } from "@/lib/utils"
import type { TodayItem } from "@/api/today"

const FIRST = 5

/** Today's shortlist (PRD R9): ranked real, open jobs that fit, each with plain reasons. */
export function TodayShortlist() {
  const { data, isLoading, error } = useToday()
  const refresh = useRefreshToday()
  const [refreshing, setRefreshing] = useState(false)
  const [all, setAll] = useState(false)
  const navigate = useNavigate()

  const onRefresh = async () => {
    setRefreshing(true)
    try { await refresh() } finally { setRefreshing(false) }
  }

  return (
    <section className="mb-6" aria-labelledby="today-shortlist-title">
      <div className="mb-2 flex items-end justify-between gap-3">
        <div>
          <h2 id="today-shortlist-title" className="text-[15px] font-medium tracking-tight text-text-primary">
            Your best jobs today
          </h2>
          {data && (
            <p className="mt-0.5 text-[12px] text-text-secondary">
              {data.shortlist.length} of {data.eligible} real, open jobs that fit you
              {data.new_today > 0 && <> · {data.new_today} found in the last day and a half</>}
            </p>
          )}
        </div>
        <div className="flex items-center gap-2">
          <button
            onClick={onRefresh}
            disabled={refreshing}
            className="flex items-center gap-1.5 rounded-lg border border-border bg-white/[0.02] px-3 py-1.5 text-[12px] font-medium text-text-primary transition hover:bg-white/[0.04] disabled:opacity-60"
          >
            <RefreshCw className={cn("h-3 w-3", refreshing && "animate-spin")} />
            {refreshing ? "Re-ranking…" : "Re-rank"}
          </button>
          <button
            onClick={() => navigate("/discover")}
            className="rounded-lg px-3 py-1.5 text-[12px] font-medium text-accent-sub transition hover:bg-accent/[0.06]"
          >
            All jobs
          </button>
        </div>
      </div>

      {isLoading ? (
        <div className="space-y-2" aria-busy="true">
          {[0, 1, 2].map((i) => <div key={i} className="h-[104px] animate-pulse rounded-xl border border-border bg-surface" />)}
          <p className="text-[12px] text-text-secondary">Ranking your jobs — the first load of the day takes about 10 seconds.</p>
        </div>
      ) : error ? (
        <div className="rounded-xl border border-red/20 bg-red/[0.04] p-4 text-[13px] text-text-secondary">
          Could not load today&apos;s shortlist. Check that the backend is running, then press Re-rank.
        </div>
      ) : !data || data.shortlist.length === 0 ? (
        <div className="rounded-xl border border-border bg-surface p-5 text-center">
          <p className="text-[13px] text-text-secondary">No real, open jobs that fit you yet.</p>
          <p className="mt-1 text-[12px] text-text-secondary">
            Run discovery, or set your target roles and locations in Settings so the fit check knows what you want.
          </p>
        </div>
      ) : (
        <>
        <ol className="space-y-2">
          {/* "New" only means something when some jobs are not new */}
          {data.shortlist.slice(0, all ? undefined : FIRST).map((item, i) => (
            <ShortlistRow key={item.job.id} item={item} rank={i + 1}
              showNew={item.is_new && data.shortlist.some((x) => !x.is_new)} />
          ))}
        </ol>
        {!all && data.shortlist.length > FIRST && (
          <button type="button" onClick={() => setAll(true)} className="mt-2 w-full rounded-lg border border-border py-2 text-[12px] font-medium text-text-secondary transition hover:border-border-hover hover:text-text-primary">
            Show {data.shortlist.length - FIRST} more
          </button>
        )}
        </>
      )}
    </section>
  )
}

function ShortlistRow({ item, rank, showNew }: { item: TodayItem; rank: number; showNew: boolean }) {
  const { job } = item
  const hide = useHideJob()
  const save = useCreateApplication()
  const qc = useQueryClient()
  const fit = Math.round(item.fit_score ?? 0)
  const real = job.real_score ?? 0
  return (
    <li className="group flex flex-wrap gap-x-3.5 gap-y-3 rounded-xl border border-border bg-surface p-4 transition hover:border-border-hover hover:bg-surface-hover sm:flex-nowrap">
      <span className="mt-0.5 w-5 shrink-0 text-right font-mono text-[11px] text-text-faint">{rank}</span>
      <div className="min-w-0 flex-1 basis-[calc(100%-2.5rem)] sm:basis-auto">
        <div className="flex flex-wrap items-center gap-1.5">
          <Link to={`/jobs/${job.id}`} className="truncate text-[14px] font-medium text-text-primary hover:underline">
            {job.title}
          </Link>
          {showNew && (
            <span className="inline-flex items-center gap-1 rounded-md bg-accent/[0.08] px-1.5 py-0.5 text-[9px] font-medium text-accent-sub">
              <Sparkles className="h-2.5 w-2.5" aria-hidden="true" /> New
            </span>
          )}
          <span
            title={item.real_reasons.join(" · ") || "No warning signs found"}
            className={cn("rounded-md px-1.5 py-0.5 text-[9px] font-medium",
              real >= 80 ? "bg-green/[0.08] text-green" : "bg-amber/[0.08] text-amber")}
          >
            {real >= 80 ? `Real job ${real}` : `Check first ${real}`}
          </span>
          {fit > 0 && <span className="rounded-md bg-white/[0.04] px-1.5 py-0.5 font-mono text-[9px] text-text-muted">Fit {fit}</span>}
        </div>
        <p className="mt-0.5 truncate text-[12px] text-text-muted">{sanitizeCompany(job.company)}</p>
        <ul className="mt-2 space-y-0.5">
          {item.why.map((line) => (
            <li key={line} className="text-[12px] leading-[1.5] text-text-secondary">
              <span className="mr-1.5 text-text-faint" aria-hidden="true">·</span>{line}
            </li>
          ))}
        </ul>
      </div>
      <div className="ml-8 flex min-w-0 flex-1 basis-full flex-row flex-wrap items-center gap-1.5 sm:ml-0 sm:flex-none sm:basis-auto sm:shrink-0 sm:flex-col sm:items-end">
        <Link
          to={`/studio/${job.id}`}
          className="flex items-center gap-1.5 rounded-lg bg-accent/90 px-3 py-1.5 text-[12px] font-medium text-white transition hover:bg-accent"
        >
          <Wand2 className="h-3 w-3" aria-hidden="true" /> Prepare
        </Link>
        {job.url && (
          <a
            href={job.url}
            target="_blank"
            rel="noreferrer"
            className="flex items-center gap-1 rounded-lg px-2 py-1 text-[11px] text-text-muted transition hover:bg-white/[0.04] hover:text-text-primary"
          >
            Posting <ExternalLink className="h-2.5 w-2.5" aria-hidden="true" />
          </a>
        )}
        <button
          onClick={() => save.mutate(job.id, { onSuccess: () => qc.invalidateQueries({ queryKey: ["today"] }) })}
          disabled={save.isPending}
          title="Add to the Saved column of your Applications board"
          className="flex items-center gap-1 rounded-lg px-2 py-1 text-[11px] text-text-muted transition hover:bg-white/[0.04] hover:text-text-primary disabled:opacity-50"
        >
          <Bookmark className="h-2.5 w-2.5" aria-hidden="true" /> {save.isPending ? "Saving…" : "Save"}
        </button>
        <button
          onClick={() => hide.mutate({ jobId: job.id, hide: true })}
          disabled={hide.isPending}
          className="flex items-center gap-1 rounded-lg px-2 py-1 text-[11px] text-text-faint transition hover:bg-white/[0.04] hover:text-text-secondary disabled:opacity-50"
        >
          <EyeOff className="h-2.5 w-2.5" aria-hidden="true" /> Not for me
        </button>
      </div>
    </li>
  )
}
