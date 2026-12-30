import { useEffect, useState } from "react"
import { Link, useSearchParams } from "react-router-dom"
import { Compass, MapPin, ExternalLink, Building2, EyeOff, X } from "lucide-react"
import { motion, AnimatePresence } from "framer-motion"
import { Topbar } from "@/components/layout/topbar"
import { LoadError } from "@/components/ui/load-error"
import { PastePostButton } from "@/components/jobs/paste-post"
import { useJobDetail, useHideJob, useDiscoverJobs, DISCOVER_PAGE_SIZE } from "@/hooks/use-jobs"
import { Pagination } from "@/components/ui/pagination"
import { useDashboard } from "@/hooks/use-dashboard"
import { runPipeline, pasteJD } from "@/api/pipeline"
import { cn, sanitizeCompany, scoreColor, scoreBgColor, scoreLabel, statusLabel, statusColor, truncate } from "@/lib/utils"
import { useQuery } from "@tanstack/react-query"
import { fetchJobSourcesForJob } from "@/api/job_sources"
import { DISCOVER_FILTER_KEYS } from "@/api/jobs"
import { PriorityBadge } from "@/components/ui/priority-badge"
import { MatchScore } from "@/components/ui/match-score"
import type { Job, MatchDetails } from "@/types/api"

function derivePriority(score: number | null | undefined): string {
  const s = score ?? 0
  if (s >= 80) return "HOT"
  if (s >= 65) return "WARM"
  if (s >= 45) return "REVIEW"
  return "COLD"
}

const EXPERIENCE_OPTIONS = [
  { value: "all", label: "Any experience" },
  { value: "fresher", label: "Entry (0–1 yrs)" },
  { value: "intermediate", label: "Mid (2–4 yrs)" },
  { value: "senior", label: "Senior (5+ yrs)" },
  { value: "unspecified", label: "Not specified" },
] as const

// Values must match core/services/job_filters.py (the server whitelists them).
const JOB_TYPE_OPTIONS = [
  { value: "all", label: "Any job type" },
  { value: "fulltime", label: "Full-time" },
  { value: "newgrad", label: "New grad" },
  { value: "internship", label: "Internship" },
] as const
const POSTED_OPTIONS = [
  { value: "all", label: "Any time" },
  { value: "1", label: "Past 24 hours" },
  { value: "3", label: "Past 3 days" },
  { value: "7", label: "Past week" },
  { value: "14", label: "Past 2 weeks" },
  { value: "30", label: "Past month" },
] as const
const LOCATION_OPTIONS = [
  { value: "all", label: "Anywhere" },
  { value: "remote", label: "Remote" },
  { value: "india", label: "India" },
  { value: "us", label: "United States" },
  { value: "canada", label: "Canada" },
  { value: "uk", label: "United Kingdom" },
  { value: "europe", label: "Europe" },
] as const
const CATEGORY_OPTIONS = [
  { value: "all", label: "All roles" },
  { value: "software", label: "Software" },
  { value: "data_ai", label: "Data / ML / AI" },
  { value: "devops", label: "DevOps / SRE" },
  { value: "security", label: "Security" },
  { value: "hardware", label: "Hardware" },
  { value: "product_design", label: "Product / Design" },
  { value: "research", label: "Research" },
  { value: "finance", label: "Finance / Quant" },
] as const
const SORT_OPTIONS = [
  { value: "newest", label: "Newest first" },
  { value: "oldest", label: "Oldest first" },
  { value: "company_az", label: "Company A–Z" },
  { value: "company_za", label: "Company Z–A" },
] as const

const FILTERS_STORAGE_KEY = "applyr.discover.filters"
const selectCls = "h-8 rounded-lg border border-border bg-white/[0.02] px-2 text-xs text-text-secondary outline-none transition-colors hover:border-border-hover focus:border-accent/60"

// Same rule as the server's job_type filter: the source's tag, else the title.
function jobKind(job: Pick<Job, "type" | "title">): "internship" | "newgrad" | null {
  const t = (job.title || "").toLowerCase()
  if (job.type === "internship" || /\b(intern|interns|internship|co-?op)\b/.test(t)) return "internship"
  if (job.type === "newgrad" || /\b(new grad|new graduate|graduate|university grad|early career|entry[- ]level|campus)\b/.test(t)) return "newgrad"
  return null
}

function postedAgo(iso: string | null | undefined, now = Date.now()): string | null {
  if (!iso) return null
  const t = Date.parse(iso)
  if (Number.isNaN(t)) return null
  const days = Math.floor((now - t) / 86_400_000)
  if (days <= 0) return "today"
  if (days === 1) return "1d ago"
  if (days < 30) return `${days}d ago`
  const months = Math.floor(days / 30)
  return `${months}mo ago`
}

export default function DiscoverJobsPage({ embedded = false }: { embedded?: boolean }) {
  const [searchParams, setSearchParams] = useSearchParams()
  const qParam = searchParams.get("q") || ""
  const expParam = searchParams.get("experience") || "all"
  const pageParam = Math.max(1, parseInt(searchParams.get("page") || "1", 10) || 1)
  const jobTypeParam = searchParams.get("job_type") || "all"
  const postedParam = searchParams.get("posted_within") || "all"
  const locationParam = searchParams.get("location") || "all"
  const categoryParam = searchParams.get("category") || "all"
  const bigTechParam = searchParams.get("big_tech") === "1"
  const showHiddenParam = searchParams.get("show_hidden") === "1"
  const sortParam = searchParams.get("sort") || "newest"
  const { data: result, isLoading, error, refetch } = useDiscoverJobs({
    q: qParam, experience: expParam, page: pageParam, job_type: jobTypeParam, posted_within: postedParam,
    location: locationParam, category: categoryParam, big_tech: bigTechParam, sort: sortParam === "newest" ? undefined : sortParam,
    show_hidden: showHiddenParam,
  })
  const trustHidden = result?.trust_hidden ?? 0
  const jobs = result?.jobs
  const filteredTotal = result?.filtered_total ?? 0
  const totalPages = result?.total_pages ?? 0
  const pageSize = result?.page_size || DISCOVER_PAGE_SIZE
  const { analytics } = useDashboard()
  const totalLibrary = (analytics as any)?.total_jobs || jobs?.length || 0
  const [selectedJobId, setSelectedJobId] = useState<number | null>(null)
  const { data: jobDetail } = useJobDetail(selectedJobId)
  // Local input state; debounced into the URL (single backend request per pause).
  const [qInput, setQInput] = useState(qParam)
  useEffect(() => { setQInput(qParam) }, [qParam])
  useEffect(() => {
    if (qInput === qParam) return
    const t = setTimeout(() => {
      setSearchParams((prev) => {
        const next = new URLSearchParams(prev)
        if (qInput.trim()) next.set("q", qInput.trim())
        else next.delete("q")
        next.delete("page")
        return next
      })
    }, 400)
    return () => clearTimeout(t)
  }, [qInput, qParam, setSearchParams])
  const setPage = (p: number) => {
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev)
      if (!p || p <= 1) next.delete("page")
      else next.set("page", String(p))
      return next
    })
  }
  // One setter for every filter; "all"/defaults are removed from the URL.
  const setFilter = (key: string, value: string) => {
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev)
      if (!value || value === "all" || (key === "sort" && value === "newest") || ((key === "big_tech" || key === "show_hidden") && value !== "1")) next.delete(key)
      else next.set(key, value)
      next.delete("page")
      return next
    })
  }
  const resetSearch = () => {
    setQInput("")
    setSearchParams((prev) => {
      const next = new URLSearchParams(prev)
      next.delete("q")
      for (const k of DISCOVER_FILTER_KEYS) next.delete(k)
      next.delete("page")
      return next
    })
  }
  // Remember filters between visits: restore them when /discover opens bare,
  // and save whatever the URL holds after that.
  const filterString = DISCOVER_FILTER_KEYS.map((k) => `${k}=${searchParams.get(k) || ""}`).join("&")
  const [restored, setRestored] = useState(false)
  useEffect(() => {
    if (restored) return
    setRestored(true)
    if (DISCOVER_FILTER_KEYS.some((k) => searchParams.has(k))) return
    try {
      const saved = JSON.parse(localStorage.getItem(FILTERS_STORAGE_KEY) || "{}") as Record<string, string>
      const keys = Object.keys(saved).filter((k) => (DISCOVER_FILTER_KEYS as readonly string[]).includes(k) && saved[k])
      if (keys.length) {
        setSearchParams((prev) => {
          const next = new URLSearchParams(prev)
          for (const k of keys) next.set(k, saved[k])
          return next
        }, { replace: true })
      }
    } catch { /* ignore bad storage */ }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [])
  useEffect(() => {
    if (!restored) return
    const saved: Record<string, string> = {}
    for (const k of DISCOVER_FILTER_KEYS) { const v = searchParams.get(k); if (v) saved[k] = v }
    try { localStorage.setItem(FILTERS_STORAGE_KEY, JSON.stringify(saved)) } catch { /* storage full/blocked */ }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [filterString, restored])
  const activeFilterCount = DISCOVER_FILTER_KEYS.filter((k) => k !== "sort" && searchParams.has(k)).length
  const hasActiveSearch = Boolean(qParam) || activeFilterCount > 0
  // Clamp stale page numbers (filter change shrank the universe, or the last
  // job on this page was hidden) to the last valid page — never strand the
  // user on an empty page.
  const effPages = totalPages > 0 ? totalPages : 1
  useEffect(() => {
    if (!isLoading && pageParam > effPages) setPage(effPages)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [isLoading, pageParam, effPages])

  // Phase 47: Discover is a chronological library surface. The server page
  // renders as-is — no client-side fit_score sorting, no "best" threshold,
  // no frontend universe filtering — so displayed rows always equal the
  // server-reported filtered_total. Scores remain visible as card metadata.
  const displayJobs = jobs || []
  const matchingCount = filteredTotal
  const rangeStart = filteredTotal === 0 ? 0 : (pageParam - 1) * pageSize + 1
  const rangeEnd = Math.min(filteredTotal, pageParam * pageSize)

  return (
    <>
      {!embedded && <Topbar title="Jobs" icon={<Compass className="h-4 w-4" />} />}
      <div className="flex flex-1 overflow-hidden">
        {/* Job list */}
        <div className="flex-1 overflow-y-auto p-6">
          <div className="mb-4 flex items-center justify-between">
            <div>
              <h2 className="text-[15px] font-medium tracking-tight">Discover Jobs</h2>
              <p className="text-[12px] text-text-muted">Browse jobs discovered for your profile</p>
              <p className="text-[11px] text-text-faint">
                {hasActiveSearch
                  ? `Showing ${rangeStart}–${rangeEnd} of ${matchingCount} matching filters · ${totalLibrary} in library`
                  : `Showing ${rangeStart}–${rangeEnd} of ${matchingCount} in library`}
              </p>
            </div>
            <div className="flex items-center gap-2">
              <input
                value={qInput}
                onChange={(e) => setQInput(e.target.value)}
                placeholder="Search jobs, companies, skills…"
                aria-label="Search jobs, companies, skills"
                className="h-8 w-52 rounded-lg border border-border bg-white/[0.02] px-3 text-xs text-text-primary outline-none focus:border-accent/60 placeholder:text-text-faint"
              />
              <select
                value={sortParam}
                onChange={(e) => setFilter("sort", e.target.value)}
                aria-label="Sort jobs"
                className={selectCls}
              >
                {SORT_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
              </select>
              <span className="text-[11px] text-text-faint">{matchingCount} opportunities</span>
              <PastePostButton />
            </div>
          </div>

          {/* Filter bar */}
          <div className="mb-4 flex flex-wrap items-center gap-1.5" role="group" aria-label="Job filters">
            <select value={jobTypeParam} onChange={(e) => setFilter("job_type", e.target.value)} aria-label="Filter by job type" className={selectCls}>
              {JOB_TYPE_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
            <select value={postedParam} onChange={(e) => setFilter("posted_within", e.target.value)} aria-label="Filter by date posted" className={selectCls}>
              {POSTED_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
            <select value={locationParam} onChange={(e) => setFilter("location", e.target.value)} aria-label="Filter by location" className={selectCls}>
              {LOCATION_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
            <select value={categoryParam} onChange={(e) => setFilter("category", e.target.value)} aria-label="Filter by role category" className={selectCls}>
              {CATEGORY_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
            <select
              value={expParam}
              onChange={(e) => setFilter("experience", e.target.value)}
              aria-label="Filter by experience level"
              title="Filter by experience level (Not specified = posting states no explicit years)"
              className={selectCls}
            >
              {EXPERIENCE_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
            </select>
            <button
              type="button"
              aria-pressed={bigTechParam}
              onClick={() => setFilter("big_tech", bigTechParam ? "" : "1")}
              title="Only big tech companies (FAANG+, e.g. Google, Microsoft, Nvidia, OpenAI)"
              className={cn(
                "flex h-8 items-center gap-1.5 rounded-lg border px-2.5 text-xs transition-all active:scale-[0.97]",
                bigTechParam
                  ? "border-accent/40 bg-accent/[0.08] text-accent-sub"
                  : "border-border bg-white/[0.02] text-text-secondary hover:border-border-hover"
              )}
            >
              <Building2 className="h-3.5 w-3.5" />Big tech
            </button>
            {(trustHidden > 0 || showHiddenParam) && (
              <button
                type="button"
                aria-pressed={showHiddenParam}
                onClick={() => setFilter("show_hidden", showHiddenParam ? "" : "1")}
                className={cn(
                  "flex h-8 items-center gap-1.5 rounded-lg border px-2.5 text-xs transition-all active:scale-[0.97]",
                  showHiddenParam
                    ? "border-accent/40 bg-accent/[0.08] text-accent-sub"
                    : "border-border bg-white/[0.02] text-text-secondary hover:border-border-hover"
                )}
              >
                <EyeOff className="h-3.5 w-3.5" />Show hidden jobs{trustHidden > 0 ? ` (${trustHidden})` : ""}
              </button>
            )}
            {hasActiveSearch && (
              <button
                type="button"
                onClick={resetSearch}
                className="flex h-8 items-center gap-1 rounded-lg px-2 text-[11px] text-text-faint transition-colors hover:text-text-secondary active:scale-[0.97]"
              >
                <X className="h-3 w-3" />Clear{activeFilterCount > 0 ? ` (${activeFilterCount})` : ""}
              </button>
            )}
          </div>

          {isLoading ? (
            <div className="space-y-3">
              {[1, 2, 3, 4].map((i) => <div key={i} className="h-24 animate-shimmer rounded-xl" />)}
            </div>
          ) : error && !result ? (
            <LoadError what="jobs" onRetry={() => refetch()} />
          ) : displayJobs.length === 0 ? (
            hasActiveSearch ? (
              <div className="flex flex-col items-center justify-center gap-2 py-16 text-text-muted">
                <Compass className="h-8 w-8 opacity-15" />
                <p className="text-[13px]">No jobs match these filters</p>
                <button onClick={resetSearch} className="text-[11px] text-accent-sub transition-colors hover:text-text-primary">Clear filters</button>
              </div>
            ) : (
              <div className="flex flex-col items-center justify-center gap-2 py-16 text-text-muted">
                <Compass className="h-8 w-8 opacity-15" />
                <p className="text-[13px]">No opportunities yet</p>
                <p className="text-[11px] text-text-faint">Click &quot;Run Discovery&quot; to find matching roles</p>
              </div>
            )
          ) : (
            <div className="space-y-2">
              <AnimatePresence>
                {displayJobs.map((job, i) => (
                  <JobCard
                    key={job.id}
                    job={job}
                    index={i}
                    isSelected={selectedJobId === job.id}
                    onSelect={() => setSelectedJobId(job.id)}
                  />
                ))}
              </AnimatePresence>
              {matchingCount > 0 && (
                <Pagination page={pageParam} pageSize={pageSize} total={matchingCount} onPageChange={setPage} />
              )}
            </div>
          )}
        </div>

        {/* Detail panel */}
        <AnimatePresence>
          {selectedJobId && jobDetail && (
            <motion.div
              initial={{ width: 0, opacity: 0 }}
              animate={{ width: 420, opacity: 1 }}
              exit={{ width: 0, opacity: 0 }}
              transition={{ duration: 0.25 }}
              className="shrink-0 overflow-y-auto border-l border-border bg-bg-secondary"
            >
              <JobDetailPanel job={jobDetail.job} match={jobDetail.match} onClose={() => setSelectedJobId(null)} />
            </motion.div>
          )}
        </AnimatePresence>
      </div>
    </>
  )
}

function getApplicationBadge(app: any): { label: string; cls: string } {
  if (!app || !app.state) return { label: "Not Applied", cls: "bg-white/[0.04] text-text-faint border border-border" }
  const s = String(app.state)
  const map: Record<string, { label: string; cls: string }> = {
    PREPARING: { label: "Preparing", cls: "bg-amber/[0.08] text-amber border border-amber/20" },
    READY_TO_APPLY: { label: "Ready to Apply", cls: "bg-accent/[0.08] text-accent-sub border border-accent/20" },
    APPLIED: { label: "✓ Applied", cls: "bg-green/[0.08] text-green border border-green/20" },
    SCREENING: { label: "Screening", cls: "bg-blue/[0.08] text-blue border border-blue/20" },
    INTERVIEW: { label: "Interview", cls: "bg-purple/[0.08] text-purple border border-purple/20" },
    FINAL: { label: "Final", cls: "bg-purple/[0.08] text-purple border border-purple/20" },
    OFFER: { label: "Offer", cls: "bg-green/[0.12] text-green border border-green/30" },
    CLOSED: { label: "Closed", cls: "bg-white/[0.04] text-text-faint border border-border" },
    DISCOVERED: { label: "Discovered", cls: "bg-white/[0.04] text-text-faint border border-border" },
  }
  if (map[s]) return map[s]
  // fallback for CLOSED with outcome
  if (s === "CLOSED") return { label: "Closed", cls: "bg-white/[0.04] text-text-faint border border-border" }
  return { label: s, cls: "bg-white/[0.04] text-text-muted border border-border" }
}

/** Real-job check (PRD phase 1): green = trustworthy, amber = check before applying, grey = hidden by default. */
function RealJobBadge({ job }: { job: Job }) {
  const s = job.real_score ?? 0
  const closed = Boolean(job.closed_at)
  const label = closed ? "Closed" : s >= 80 ? `Real job ${s}` : s >= 50 ? `Check first ${s}` : `Likely stale ${s}`
  const cls = closed || s < 50 ? "bg-white/[0.04] text-text-faint border border-border"
    : s >= 80 ? "bg-green/[0.08] text-green" : "bg-amber/[0.08] text-amber"
  return <span className={cn("rounded-md px-1.5 py-0.5 text-[9px] font-medium", cls)}>{label}</span>
}

function JobCard({ job, index, isSelected, onSelect }: { job: Job; index: number; isSelected: boolean; onSelect: () => void }) {
  const score = job.fit_score || 0
  const isBest = score >= 70
  const hideMut = useHideJob()
  let matchDetails: MatchDetails | null = null
  try { if (job.match_details_json) matchDetails = JSON.parse(job.match_details_json) } catch { /* ignore */ }
  const matchedSkills = matchDetails?.matched_skills || matchDetails?.skills_to_highlight || []

  return (
    <motion.div
      initial={{ opacity: 0, y: 4 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ delay: index * 0.015, duration: 0.2 }}
      whileHover={{ y: -2 }}
      whileTap={{ scale: 0.99 }}
      onClick={onSelect}
      className={cn(
        "flex cursor-pointer items-start gap-3.5 rounded-xl border p-4 transition-all duration-150",
        isSelected
          ? "border-accent/20 bg-accent/[0.03] ring-1 ring-accent/10"
          : "border-border bg-surface hover:border-border-hover hover:bg-surface-hover"
      )}
    >
      {/* Score + Priority */}
      <div className="flex flex-col items-center gap-1 shrink-0">
        <MatchScore score={job.fit_score} label="" showBar={false} size="sm" />
        {job.fit_score == null
          ? <span className="text-center text-[9px] leading-tight text-text-faint">Not scored<br />yet</span>
          : <PriorityBadge tier={derivePriority(job.fit_score)} size="sm" />}
      </div>

      {/* Body */}
      <div className="min-w-0 flex-1">
        <div className="flex items-center gap-2">
          <span className="text-[11px] font-medium uppercase tracking-wider text-text-muted">
            {sanitizeCompany(job.company)}
          </span>
          {(() => { const b = getApplicationBadge((job as any).application_status); return <span className={`rounded-md px-1.5 py-0.5 text-[9px] font-medium ${b.cls}`}>{b.label}{ (job as any).application_status?.applied_at ? ` · ${new Date((job as any).application_status.applied_at).toLocaleDateString()}` : ""}</span> })()}
        </div>
        <div className="mt-0.5 text-[14px] font-medium text-text-primary">{job.title || "Role"}</div>
        <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 whitespace-nowrap text-[11px] text-text-faint">
          <span className="flex min-w-0 max-w-[280px] items-center gap-1" title={job.location || "Remote"}><MapPin className="h-2.5 w-2.5 shrink-0" /><span className="truncate">{job.location || "Remote"}</span></span>
          <span>·</span>
          <span>{job.source || "web"}</span>
          {(() => { const ago = postedAgo(job.posted_at || job.scraped_at); return ago ? <><span>·</span><span title={job.posted_at ? "Posted" : "Found by Applyr"}>{job.posted_at ? "posted " : "found "}{ago}</span></> : null })()}
          {(() => { const kind = jobKind(job); return kind ? (
            <span className={cn("rounded-md px-1.5 py-0.5 text-[9px] font-medium",
              kind === "internship" ? "bg-amber/[0.08] text-amber" : "bg-green/[0.08] text-green")}>
              {kind === "internship" ? "Internship" : "New grad"}
            </span>) : null })()}
          {typeof job.real_score === "number" && <RealJobBadge job={job} />}
          {typeof job.real_score !== "number" && (job as any).freshness_state && (
            <span className={cn(
              "rounded-md px-1.5 py-0.5 text-[9px] font-medium",
              (job as any).freshness_state === "STALE" ? "bg-white/[0.04] text-text-faint" :
              (job as any).freshness_state === "AGING" ? "bg-amber/[0.06] text-amber" :
              (job as any).freshness_state === "NEW" ? "bg-accent/[0.08] text-accent-sub" : "bg-white/[0.04] text-text-faint"
            )}>
              {(job as any).freshness_state}
            </span>
          )}
          {(job as any).is_duplicate && <span className="rounded-md border border-border px-1.5 py-0.5 text-[9px]">duplicate→{(job as any).canonical_job_id}</span>}
          {job.hr_email && <span className="rounded-md bg-green/[0.08] px-1.5 py-0.5 text-[9px] font-medium text-green">Contact found</span>}
        </div>
        {job.real_reasons && job.real_reasons.length > 0 && (
          <p className="mt-1.5 text-[11px] leading-snug text-text-faint">{job.real_reasons.join(" · ")}</p>
        )}
        {job.fit_flags && job.fit_flags.length > 0 && (
          <p className="mt-1 text-[11px] leading-snug text-amber">Not a fit: {job.fit_flags.join(" · ")}</p>
        )}
        <div className="mt-2 flex gap-1.5">
          <Link to={`/jobs/${job.id}`} onClick={e=>e.stopPropagation()} className="rounded-lg border border-border px-2.5 py-1 text-[10px] text-text-secondary transition-colors hover:bg-white/[0.03]">View details →</Link>
          <Link to={`/studio/${job.id}`} onClick={e=>e.stopPropagation()} className="rounded-lg bg-accent/90 px-2.5 py-1 text-[10px] font-medium text-white transition hover:bg-accent">Prepare</Link>
          <button onClick={e=>{e.stopPropagation(); if (!hideMut.isPending) hideMut.mutate({ jobId: job.id, hide: true })}} disabled={hideMut.isPending} title="Hide job from active discovery (reversible)" className="rounded-lg border border-border px-2.5 py-1 text-[10px] text-text-faint transition-colors hover:bg-white/[0.03] hover:text-text-secondary disabled:opacity-40">{hideMut.isPending ? "Hiding…" : "Hide job"}</button>
        </div>
        {isBest && matchedSkills.length > 0 && (
          <div className="mt-2 flex flex-wrap gap-1">
            {matchedSkills.slice(0, 4).map((s) => (
              <span key={s} className="rounded-md bg-accent/[0.06] px-1.5 py-0.5 text-[9px] font-medium text-accent-sub">✓ {s}</span>
            ))}
          </div>
        )}
        <div className="mt-2 flex items-center gap-2">
          <span className={cn("rounded-md px-2 py-0.5 text-[10px] font-medium", statusColor(job.status || "found"))}>
            {statusLabel(job.status || "found")}
          </span>
          <a href={`/studio/${job.id}`} onClick={(e)=>{e.stopPropagation()}} className="ml-auto rounded-lg bg-accent/90 px-2.5 py-0.5 text-[10px] font-medium text-white transition hover:bg-accent">Studio</a>
        </div>
      </div>
    </motion.div>
  )
}

function JobDetailPanel({ job, match, onClose }: { job: Job; match: MatchDetails | null; onClose: () => void }) {
  const [generating, setGenerating] = useState(false)
  const [running, setRunning] = useState(false)
  const hideMut = useHideJob()
  const [tab, setTab] = useState<'resume'|'cover'>('resume')
  const apiBase = (import.meta.env.VITE_API_URL || "").replace(/\/$/, "")
  const assetHref = (p?: string) => {
    if (!p) return undefined
    if (p.startsWith("http://") || p.startsWith("https://")) return p
    const path = p.startsWith("/") ? p : `/${p}`
    return apiBase ? `${apiBase}${path}` : path
  }
  const filenameFrom = (p?: string) => (p ? p.split("/").pop() || 'file' : 'file')

  const startGeneratePackage = async () => {
    if (!job?.jd_text && !job?.title) return alert("No JD text available to generate package")
    setGenerating(true)
    try {
      await pasteJD(job.jd_text || job.title || "")
      alert("Package generation started — check Pipeline logs (Run History)")
    } catch (err) {
      console.error(err)
      alert("Failed to start package generation")
    } finally {
      setGenerating(false)
    }
  }

  const startRunFullPipeline = async () => {
    setRunning(true)
    try {
      const res = await runPipeline()
      alert(`Pipeline started (run id: ${res.run_id})`)
    } catch (err) {
      console.error(err)
      alert("Failed to start pipeline")
    } finally {
      setRunning(false)
    }
  }

  const jdText = (job.jd_text || (job as any).description || job.title || '').toString()
  const extractHighlights = (text: string) => {
    if (!text) return { keywords: [] as string[], sentences: [] as string[] }
    const stop = new Set(['the','and','or','a','an','to','for','with','of','in','on','that','as','is','are','be','by','at','from'])
    const tokens = text.toLowerCase().split(/[^a-z0-9+\-#_]+/).filter(Boolean)
    const freq: Record<string, number> = {}
    tokens.forEach(t => { if (!stop.has(t) && t.length>2) freq[t] = (freq[t]||0)+1 })
    const keywords = Object.entries(freq).sort((a,b)=>b[1]-a[1]).slice(0,8).map(e=>e[0])
    const sentences = text.split(/(?<=[.!?])\s+/).filter(Boolean).slice(0,12)
    const highlighted = sentences.filter(s => keywords.some(k=>s.toLowerCase().includes(k))).slice(0,6)
    return { keywords, sentences: highlighted.length?highlighted:sentences.slice(0,6) }
  }
  const highlights = extractHighlights(jdText)

  return (
    <div className="w-[760px] p-5">
      <div className="mb-5 flex items-start justify-between gap-4">
        <div className="flex-1">
          <div className="text-[11px] font-medium uppercase tracking-wider text-text-muted">{sanitizeCompany(job.company)}</div>
          <h2 className="mt-1 text-[20px] font-semibold tracking-tight">{job.title}</h2>
          <div className="mt-2 flex items-center gap-3 text-[11px] text-text-faint">
            <span className="inline-flex items-center gap-1"><MapPin className="h-2.5 w-2.5" />{job.location || "Remote"}</span>
            <span className="rounded-md bg-white/[0.04] px-2 py-0.5 text-[10px] font-medium">{job.source}</span>
            {job.url && (
              <a href={job.url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-accent-sub/80 transition-colors hover:text-accent-sub">
                <ExternalLink className="h-2.5 w-2.5" /> View Posting
              </a>
            )}
          </div>
          <JobAttribution jobId={job.id} />
          <button onClick={() => { if (!hideMut.isPending) hideMut.mutate({ jobId: job.id, hide: true }) }} disabled={hideMut.isPending} title="Hide job from active discovery (reversible)" className="mt-2 rounded-lg border border-border px-2.5 py-1 text-[11px] text-text-faint transition-colors hover:text-text-secondary disabled:opacity-40">{hideMut.isPending ? "Hiding…" : "Hide job"}</button>
        </div>

        <div className="flex shrink-0 items-center gap-1.5">
          <select className="rounded-lg border border-border bg-white/[0.02] px-3 py-1.5 text-[12px] text-text-primary">
            <option>Devashish_June_July (default)</option>
          </select>
          <button onClick={startGeneratePackage} disabled={generating} className="rounded-lg bg-accent/90 px-3 py-1.5 text-[12px] font-medium text-white transition hover:bg-accent disabled:opacity-40">{generating ? 'Generating…' : 'Generate Package'}</button>
          <button onClick={startRunFullPipeline} disabled={running} className="rounded-lg border border-border bg-white/[0.02] px-3 py-1.5 text-[12px] font-medium text-text-primary transition hover:bg-white/[0.04] disabled:opacity-40">{running ? 'Starting…' : 'Run pipeline'}</button>
          <button onClick={() => window.location.href = '/settings'} className="rounded-lg border border-border px-2.5 py-1.5 text-[11px] text-text-muted transition-colors hover:text-text-secondary">Edit templates</button>
          <button onClick={onClose} className="rounded-lg p-1.5 text-text-faint transition-colors hover:bg-white/[0.03] hover:text-text-muted">✕</button>
        </div>
      </div>

      <div className="flex gap-6">
        {/* Left: Resume / Cover Letter */}
        <div className="flex-1">
          <div className="mb-3 flex gap-2">
            <button onClick={() => setTab('resume')} className={cn('flex-1 rounded-lg px-4 py-2 text-[12px] font-medium transition-colors', tab==='resume' ? 'bg-white/[0.04] text-text-primary' : 'border border-border text-text-muted hover:text-text-secondary')}>Resume</button>
            <button onClick={() => setTab('cover')} className={cn('flex-1 rounded-lg px-4 py-2 text-[12px] font-medium transition-colors', tab==='cover' ? 'bg-white/[0.04] text-text-primary' : 'border border-border text-text-muted hover:text-text-secondary')}>Cover Letter</button>
          </div>

          <div className="h-[420px] rounded-xl border border-border bg-surface p-5 overflow-auto">
            {/* JD highlights */}
            <div className="mb-3">
              <div className="text-[11px] font-medium text-text-faint">JD highlights</div>
              <div className="mt-2 flex flex-wrap gap-1.5">
                {highlights.keywords.map(k => <span key={k} className="rounded-md px-2 py-1 text-[11px] border border-border text-text-secondary">{k}</span>)}
              </div>
            </div>

            {tab === 'resume' ? (
              <div>
                {job.tailored_resume_path ? (
                  <div>
                    <div className="mb-3 text-[13px] text-text-secondary">Tailored resume available</div>
                    <a href={assetHref(`/api/jobs/${job.id}/asset/resume`)} target="_blank" rel="noopener noreferrer" download={filenameFrom(job.tailored_resume_path)} className="rounded-lg bg-accent/90 px-3 py-1.5 text-[12px] font-medium text-white transition hover:bg-accent">Download</a>
                  </div>
                ) : (
                  <div>
                    <div className="mb-3 text-[13px] text-text-secondary">No tailored resume yet.</div>
                    <div className="text-[12px] text-text-muted mb-4">Generate the application package to create tailored PDFs using the job description and your profile.</div>
                    <button onClick={startGeneratePackage} disabled={generating} className="rounded-lg bg-accent/90 px-4 py-2 text-[12px] font-medium text-white transition hover:bg-accent disabled:opacity-40">{generating ? 'Generating…' : 'Generate Package'}</button>
                  </div>
                )}
              </div>
            ) : (
              <div>
                {job.cover_letter_path ? (
                  <div>
                    <div className="mb-3 text-[13px] text-text-secondary">Cover letter available</div>
                    <a href={assetHref(`/api/jobs/${job.id}/asset/cover`)} target="_blank" rel="noopener noreferrer" download={filenameFrom(job.cover_letter_path)} className="rounded-lg bg-accent/90 px-3 py-1.5 text-[12px] font-medium text-white transition hover:bg-accent">Download cover letter</a>
                  </div>
                ) : (
                  <div>
                    <div className="mb-3 text-[13px] text-text-secondary">No cover letter generated yet.</div>
                    <div className="text-[12px] text-text-muted mb-3">Suggested short cover (copy & paste):</div>
                    <div className="rounded-xl border border-border p-4 text-[12px] text-text-secondary bg-white/[0.01]">
                      <div style={{ marginBottom: 8 }}><strong>Dear Hiring Manager,</strong></div>
                      <div style={{ marginBottom: 8 }}>{match?.explanation || 'I am excited to apply for this role.'}</div>
                      <div style={{ marginBottom: 8 }}>Key fit: {(match?.skills_to_highlight || []).slice(0,4).join(', ')}</div>
                      <div>Best regards,</div>
                      <div>Your name</div>
                    </div>
                    <div className="mt-3 flex gap-2">
                      <button onClick={() => navigator.clipboard?.writeText((match?.explanation || '') + '\n\n' + ((match?.skills_to_highlight||[]).slice(0,4).join(', ')))} className="rounded-lg border border-border px-3 py-1.5 text-[12px] text-text-secondary transition hover:bg-white/[0.03]">Copy</button>
                      <button onClick={startGeneratePackage} disabled={generating} className="rounded-lg bg-accent/90 px-3 py-1.5 text-[12px] font-medium text-white transition hover:bg-accent disabled:opacity-40">Generate package</button>
                    </div>
                  </div>
                )}
              </div>
            )}
          </div>
        </div>

        {/* Right: Match + Outreach */}
        <aside className="w-80 space-y-3">
          {/* Signal / Score */}
          <div className="rounded-xl border border-border bg-surface p-4">
            <div className="flex items-center justify-between">
              <div>
                <div className="text-[10px] font-medium uppercase tracking-wider text-text-faint">Signal score</div>
                <div className="mt-1 text-[18px] font-semibold">{match ? Math.round(match.final_score || 0) : (job.fit_score || 0)}/100</div>
              </div>
              <div className="text-[11px] text-text-muted">{match?.recommendation || '—'}</div>
            </div>
            {match?.explanation && <p className="mt-3 text-[12px] text-text-muted leading-relaxed">{match.explanation}</p>}
          </div>

          {/* Source Attribution (33.1-33.3,33.10) */}
          <JobAttributionDetailed jobId={job.id} />

          {/* Proof Pack / Outreach */}
          <div className="rounded-xl border border-border bg-surface p-4">
            <div className="text-[10px] font-medium uppercase tracking-wider text-text-faint">Proof pack</div>
            <div className="mt-2 rounded-lg bg-green/[0.04] p-3 text-[12px] text-text-secondary">Why I fit: {match?.skills_to_highlight?.slice(0,3).join(', ') || '—'}</div>
            <div className="mt-3 text-[11px] text-text-faint">Proof snippet</div>
            <div className="mt-1 text-[12px] text-text-muted">{match?.why_this_score || job.title}</div>
          </div>

          <div className="rounded-xl border border-border bg-surface p-4">
            <div className="text-[10px] font-medium uppercase tracking-wider text-text-faint">Outreach Messages</div>
            <div className="mt-2 rounded-lg bg-accent/[0.06] p-3 text-[12px] text-text-secondary">3-line founder message<br/>{match?.explanation ? truncate(match.explanation, 90) : 'Quick message to start outreach'}</div>
            <div className="mt-3 text-[11px] text-text-faint">Cold email</div>
            <div className="mt-1 text-[12px] text-text-muted">{job.email_subject || 'Subject: Relevant background'}</div>
          </div>

          {/* Follow-up presets */}
          <div className="rounded-xl border border-border bg-surface p-4">
            <div className="text-[10px] font-medium uppercase tracking-wider text-text-faint">Follow-up</div>
            <div className="mt-2 flex gap-2">
              <button className="rounded-lg bg-green/[0.08] px-3 py-1.5 text-[11px] font-medium text-green transition hover:bg-green/[0.12]">2 days</button>
              <button className="rounded-lg border border-border px-3 py-1.5 text-[11px] text-text-secondary transition hover:bg-white/[0.03]">5 days</button>
              <button className="rounded-lg border border-border px-3 py-1.5 text-[11px] text-text-secondary transition hover:bg-white/[0.03]">10 days</button>
            </div>
          </div>
        </aside>
      </div>
    </div>
  )
}

function JobAttribution({ jobId }: { jobId: number }) {
  const { data } = useQuery({ queryKey: ["job-sources", jobId], queryFn: () => fetchJobSourcesForJob(jobId), enabled: !!jobId })
  if (!data || data.count < 2) return null
  return <div className="mt-1 text-[10px] text-text-faint">Discovered via {data.count} sources: {data.sources.slice(0,3).map(s=> s.host).join(", ")}</div>
}

function JobAttributionDetailed({ jobId }: { jobId: number }) {
  const { data } = useQuery({ queryKey: ["job-sources", jobId], queryFn: () => fetchJobSourcesForJob(jobId), enabled: !!jobId })
  if (!data) return null
  const sources = data.sources || []
  const primary = data.primary
  return (
    <div className="rounded-xl border border-border bg-surface p-4">
      <div className="text-[10px] font-medium uppercase tracking-wider text-text-faint">Discovered via {sources.length || 1} source{sources.length===1?"":"s"} (33.1)</div>
      {sources.length ? (
        <div className="mt-2 space-y-1">
          {sources.map((s:any)=> (
            <div key={s.source_id} className="flex items-center justify-between rounded bg-white/[0.01] px-2 py-1 border border-border/30 text-[11px]">
              <span className="truncate">{s.name || s.host} • {s.mode} • {s.host}</span>
              <a href={s.url} target="_blank" rel="noopener noreferrer" className="shrink-0 text-accent-sub text-[10px]">Open</a>
            </div>
          ))}
        </div>
      ) : <div className="mt-2 text-[11px] text-text-muted">Primary: {primary?.source || "unknown"} <a href={primary?.url} target="_blank" rel="noopener noreferrer" className="ml-1 text-accent-sub">View</a></div>}
      {primary?.best_application_url && primary.best_application_url !== primary?.url && (
        <div className="mt-3 rounded bg-emerald-500/10 border border-emerald-500/20 p-2 text-[11px]">
          <div className="font-medium text-emerald-400">★ Best Application Source</div>
          <div className="text-text-muted">Official employer application</div>
          <a href={primary.best_application_url} target="_blank" rel="noopener noreferrer" className="text-accent-sub">{primary.best_application_url}</a>
        </div>
      )}
      {sources.length>1 && <div className="mt-2 text-[10px] text-text-faint">Found on {sources.length} sources — one canonical opportunity</div>}
    </div>
  )
}