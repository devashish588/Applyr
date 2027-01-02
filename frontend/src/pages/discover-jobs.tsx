import { useEffect, useState } from "react"
import { Link, useNavigate, useSearchParams } from "react-router-dom"
import { Compass, MapPin, ExternalLink, Building2, EyeOff, X } from "lucide-react"
import { motion, AnimatePresence } from "framer-motion"
import { Topbar } from "@/components/layout/topbar"
import { LoadError } from "@/components/ui/load-error"
import { PastePostButton } from "@/components/jobs/paste-post"
import { useHideJob, useDiscoverJobs, DISCOVER_PAGE_SIZE } from "@/hooks/use-jobs"
import { Pagination } from "@/components/ui/pagination"
import { cn, sanitizeCompany } from "@/lib/utils"
import { FoundOn } from "@/components/jobs/found-on"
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
  { value: "best", label: "Best fit first" },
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

export default function DiscoverJobsPage({ embedded = false, almost = false, hiddenOnly = false }: { embedded?: boolean; almost?: boolean; hiddenOnly?: boolean }) {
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
  const sortParam = searchParams.get("sort") || "best"
  const { data: result, isLoading, error, refetch } = useDiscoverJobs({
    q: qParam, experience: expParam, page: pageParam, job_type: jobTypeParam, posted_within: postedParam,
    location: locationParam, category: categoryParam, big_tech: bigTechParam, sort: sortParam,
    show_hidden: showHiddenParam && !almost && !hiddenOnly, almost, hidden_only: hiddenOnly,
  })
  const trustHidden = result?.trust_hidden ?? 0
  const jobs = result?.jobs
  const filteredTotal = result?.filtered_total ?? 0
  const totalPages = result?.total_pages ?? 0
  const pageSize = result?.page_size || DISCOVER_PAGE_SIZE
  const navigate = useNavigate()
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
      if (!value || value === "all" || (key === "sort" && value === "best") || ((key === "big_tech" || key === "show_hidden") && value !== "1")) next.delete(key)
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

  // The server sorts and counts; rows are shown as they come.
  const displayJobs = jobs || []
  const matchingCount = filteredTotal
  const rangeStart = filteredTotal === 0 ? 0 : (pageParam - 1) * pageSize + 1
  const rangeEnd = Math.min(filteredTotal, pageParam * pageSize)

  return (
    <>
      {!embedded && <Topbar title="Jobs" icon={<Compass className="h-4 w-4" />} />}
      <div className="flex flex-1 overflow-hidden">
        {/* Job list */}
        <div className="w-full min-w-0 flex-1 overflow-y-auto p-4 sm:p-6">
          <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
            <div>
              <h2 className="text-[15px] font-medium tracking-tight">{hiddenOnly ? "Jobs you hid" : almost ? "Almost fits" : "Jobs that fit you"}</h2>
              <p className="text-[12px] text-text-muted">{hiddenOnly ? "Press Bring back on any you want to see again" : almost ? "Open jobs that miss just one of your rules, such as asking for 2 years of experience" : "Open jobs that match your roles, level and places"}</p>
              <p className="text-[11px] text-text-faint">
                {!result ? (error ? "" : "Loading your jobs…") : hasActiveSearch
                  ? `Showing ${rangeStart}–${rangeEnd} of ${matchingCount} that match your filters`
                  : `Showing ${rangeStart}–${rangeEnd} of ${matchingCount}`}
              </p>
            </div>
            <div className="flex w-full flex-wrap items-center gap-2 sm:w-auto">
              <input
                value={qInput}
                onChange={(e) => setQInput(e.target.value)}
                placeholder="Search jobs, companies, skills…"
                aria-label="Search jobs, companies, skills"
                className="h-9 w-full rounded-lg sm:h-8 sm:w-52 border border-border bg-white/[0.02] px-3 text-xs text-text-primary outline-none focus:border-accent/60 placeholder:text-text-faint"
              />
              <select
                value={sortParam}
                onChange={(e) => setFilter("sort", e.target.value)}
                aria-label="Sort jobs"
                className={selectCls}
              >
                {SORT_OPTIONS.map((o) => <option key={o.value} value={o.value}>{o.label}</option>)}
              </select>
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
            {!almost && !hiddenOnly && (trustHidden > 0 || showHiddenParam) && (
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
                <EyeOff className="h-3.5 w-3.5" />Show jobs kept out{trustHidden > 0 ? ` (${trustHidden})` : ""}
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
                <p className="text-[13px]">{hiddenOnly ? "You haven't hidden any jobs" : almost ? "No near misses right now" : "No jobs that fit yet"}</p>
                <p className="text-[11px] text-text-faint">{hiddenOnly ? "Hide job puts a job here, out of your lists" : almost ? "Jobs appear here when they miss only one of your rules" : "Press Run Discovery to look for some, or check your job preferences in Settings"}</p>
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
                    onOpen={() => navigate(`/jobs/${job.id}`)}
                  />
                ))}
              </AnimatePresence>
              {matchingCount > 0 && (
                <Pagination page={pageParam} pageSize={pageSize} total={matchingCount} onPageChange={setPage} />
              )}
            </div>
          )}
        </div>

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

function JobCard({ job, index, onOpen }: { job: Job; index: number; onOpen: () => void }) {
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
      onClick={onOpen}
      className={cn(
        "flex cursor-pointer items-start gap-3.5 rounded-xl border p-4 transition-all duration-150",
        "border-border bg-surface hover:border-border-hover hover:bg-surface-hover"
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
        <Link to={`/jobs/${job.id}`} onClick={(e) => e.stopPropagation()} className="mt-0.5 block text-[14px] font-medium text-text-primary hover:underline">{job.title || "Role"}</Link>
        <div className="mt-1.5 flex flex-wrap items-center gap-x-2 gap-y-1 whitespace-nowrap text-[11px] text-text-faint">
          <span className="flex min-w-0 max-w-[280px] items-center gap-1" title={job.location || "Remote"}><MapPin className="h-2.5 w-2.5 shrink-0" /><span className="truncate">{job.location || "Remote"}</span></span>
          <span>·</span>
          <FoundOn value={job.found_on} />
          {(() => { const ago = postedAgo(job.posted_at || (job.found_on?.first_seen ? null : job.scraped_at)); return ago ? <><span>·</span><span title={job.posted_at ? "Posted" : "Found by Applyr"}>{job.posted_at ? "posted " : "found "}{ago}</span></> : null })()}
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
          <p className="mt-1 text-[11px] leading-snug text-amber">{job.fit_flags.length === 1 ? "Misses one rule" : "Not a fit"}: {job.fit_flags.join(" · ")}</p>
        )}
        <div className="mt-2 flex gap-1.5">
          <Link to={`/jobs/${job.id}`} onClick={e=>e.stopPropagation()} className="rounded-lg border border-border px-2.5 py-1 text-[10px] text-text-secondary transition-colors hover:bg-white/[0.03]">View details →</Link>
          <Link to={`/studio/${job.id}`} onClick={e=>e.stopPropagation()} className="rounded-lg bg-accent/90 px-2.5 py-1 text-[10px] font-medium text-white transition hover:bg-accent">Prepare</Link>
          <button onClick={e=>{e.stopPropagation(); if (!hideMut.isPending) hideMut.mutate({ jobId: job.id, hide: !job.hidden_at })}} disabled={hideMut.isPending} title={job.hidden_at ? "Show this job in your lists again" : "Take this job out of your lists. Jobs you hid keeps it."} className="rounded-lg border border-border px-2.5 py-1 text-[10px] text-text-faint transition-colors hover:bg-white/[0.03] hover:text-text-secondary disabled:opacity-40">{hideMut.isPending ? "One moment…" : job.hidden_at ? "Bring back" : "Hide job"}</button>
        </div>
        {isBest && matchedSkills.length > 0 && (
          <div className="mt-2 flex flex-wrap gap-1">
            {matchedSkills.slice(0, 4).map((s) => (
              <span key={s} className="rounded-md bg-accent/[0.06] px-1.5 py-0.5 text-[9px] font-medium text-accent-sub">✓ {s}</span>
            ))}
          </div>
        )}
      </div>
    </motion.div>
  )
}
