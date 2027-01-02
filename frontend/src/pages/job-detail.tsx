import { useParams, useNavigate, Link } from "react-router-dom"
import { useQuery } from "@tanstack/react-query"
import { useJobDetail, useHideJob } from "@/hooks/use-jobs"
import { fetchOpportunityIntelligence } from "@/api/opportunity"
import { useApplications, useCreateApplication, useMarkApplied } from "@/hooks/use-applications"
import { FoundOn } from "@/components/jobs/found-on"
import { JobSources } from "@/components/jobs/job-sources"
import { AskAboutJob } from "@/components/jobs/ask-about-job"
import { Topbar } from "@/components/layout/topbar"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Badge } from "@/components/ui/badge"
import { Button, buttonVariants } from "@/components/ui/button"
import { LoadError } from "@/components/ui/load-error"
import { Skeleton } from "@/components/ui/skeleton"
import { PriorityBadge } from "@/components/ui/priority-badge"
import { MatchScore } from "@/components/ui/match-score"
import { EvidenceList } from "@/components/ui/evidence-list"
import { FormattedText } from "@/components/ui/formatted-text"
import { dayAndTime } from "@/lib/dates"
import { sanitizeCompany } from "@/lib/utils"
import { JobContactCard } from "@/components/contacts/contact-finder"
import { ArrowLeft, ExternalLink, Sparkles, Target, AlertTriangle, Building, MapPin } from "lucide-react"

function derivePriority(score: number | null | undefined): string {
  const s = score ?? 0
  if (s >= 80) return "HOT"
  if (s >= 65) return "WARM"
  if (s >= 45) return "REVIEW"
  return "COLD"
}

export default function JobDetailPage() {
  const { jobId } = useParams()
  const navigate = useNavigate()
  const id = jobId ? parseInt(jobId, 10) : null
  const { data, isLoading, isError, error, refetch } = useJobDetail(id)
  const job: any = (data as any)?.job || (data as any)
  const hookMatch: any = (data as any)?.match
  const { data: apps } = useApplications()
  const application = apps?.find((a: any) => a.job_id === id && a.current_state !== "CLOSED") || null
  const applied = useMarkApplied()
  const hideMut = useHideJob()
  const saveMut = useCreateApplication()
  const isHidden = Boolean((job as any)?.hidden_at)

  if (isLoading) return (
    <>
      <Topbar parent={{ to: "/discover", label: "Jobs" }} title="Job" icon={<Target className="h-4 w-4 text-text-muted" />} />
      <div className="p-6 max-w-4xl mx-auto space-y-4">
        <Skeleton className="h-8 w-1/3 rounded-lg" />
        <Skeleton className="h-48 w-full rounded-xl" />
      </div>
    </>
  )

  if (isError || !job || !job.id) return (
    <>
      <Topbar parent={{ to: "/discover", label: "Jobs" }} title="Job" icon={<Target className="h-4 w-4 text-text-muted" />} />
      <div className="p-12 max-w-md mx-auto text-center space-y-3">
        {isError && (error as any)?.response?.status !== 404 ? <LoadError what="this job" onRetry={() => refetch()} />
          : <p className="text-sm text-text-primary">This job isn't in Applyr any more.</p>}
        <Link to="/discover" className={buttonVariants({ variant: "outline", size: "sm" })}>Back to jobs</Link>
      </div>
    </>
  )

  const match = hookMatch || (job.match_details_json ? (() => { try { return JSON.parse(job.match_details_json) } catch { return null } })() : null)
  const priority = (job as any).priority_tier || (job as any).priority || hookMatch?.priority_tier
  const appStatus: any = (job as any).application_status || null
  const appStateLabel = (() => {
    if (!appStatus) return "Not applied yet"
    const s = String(appStatus.state)
    const map: Record<string,string> = { PREPARING:"Saved", READY_TO_APPLY:"Saved", APPLIED:"Applied", SCREENING:"Applied", INTERVIEW:"Interview", FINAL:"Final round", OFFER:"Offer", CLOSED:"Closed", DISCOVERED:"Saved" }
    return map[s] || s
  })()

  return (
    <>
      <Topbar parent={{ to: "/discover", label: "Jobs" }} title="Job" icon={<Target className="h-4 w-4 text-text-muted" />} />
      <div className="w-full min-w-0 flex-1 overflow-y-auto p-4 sm:p-6 max-w-4xl mx-auto space-y-6">

        {/* Back Navigation & Main Card */}
        <div className="space-y-4">
          <Button
            variant="ghost"
            size="sm"
            onClick={() => navigate("/discover")}
            className="text-text-muted hover:text-text-primary px-0 hover:bg-transparent -ml-1 text-xs"
          >
            <ArrowLeft className="h-3.5 w-3.5 mr-1.5" /> Back to jobs
          </Button>

          <Card className="rounded-xl border-border bg-bg-secondary p-5 space-y-4">
            <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
              <div>
                <h1 className="text-lg font-semibold text-text-primary tracking-tight mb-1">{job.title}</h1>
                <div className="flex flex-wrap items-center gap-2 text-xs text-text-muted">
                  <span className="font-medium text-text-secondary flex items-center gap-1">
                    <Building className="h-3 w-3" /> {sanitizeCompany(job.company)}
                  </span>
                  {job.location && (
                    <>
                      <span>·</span>
                      <span className="flex items-center gap-1"><MapPin className="h-3 w-3" /> {job.location}</span>
                    </>
                  )}
                  {job.salary && <span>· {job.salary}</span>}
                </div>
                {job.found_on && (job.found_on.others > 0 ? (
                  <details className="mt-1.5 text-xs text-text-muted">
                    <summary className="cursor-pointer hover:text-text-primary"><FoundOn value={job.found_on} /></summary>
                    <div className="mt-2"><JobSources jobId={job.id} /></div>
                  </details>
                ) : <p className="mt-1.5 text-xs text-text-muted"><FoundOn value={job.found_on} link /></p>)}
              </div>

              <div className="flex flex-wrap items-center gap-2">
                <PriorityBadge tier={priority || derivePriority(job.fit_score ?? match?.final_score)} size="md" />
                {job.freshness_state && <Badge variant="outline">{job.freshness_state}</Badge>}
                {job.is_duplicate_of && <Badge variant="neutral">Linked Duplicate</Badge>}
              </div>
            </div>

            {job.closed_at && (
              <p role="status" className="rounded-lg border border-amber/30 bg-amber/[0.06] px-3 py-2 text-[13px] text-amber">
                This job has closed: the company took it down by {dayAndTime(job.closed_at).split(",")[0] || "now"}. You probably can't apply any more.
              </p>
            )}
            <div className="flex flex-wrap gap-2 pt-2 border-t border-border/40">
              {job.url && (
                <a href={job.url} target="_blank" rel="noreferrer">
                  <Button variant="outline" size="sm" className="h-8 text-xs gap-1.5">
                    <ExternalLink className="h-3.5 w-3.5" /> Open the post
                  </Button>
                </a>
              )}
              <Link to={`/studio/${job.id}`}>
                <Button size="sm" variant={job.closed_at ? "outline" : "primary"} className="h-8 text-xs gap-1.5">
                  <Sparkles className="h-3.5 w-3.5" /> Prepare application
                </Button>
              </Link>
              {isHidden ? (
                <Button variant="outline" size="sm" className="h-8 text-xs gap-1.5" disabled={hideMut.isPending} onClick={() => { if (id && !hideMut.isPending) hideMut.mutate({ jobId: id, hide: false }) }}>
                  {hideMut.isPending ? "Restoring…" : "Restore to discovery"}
                </Button>
              ) : (
                <Button variant="ghost" size="sm" className="h-8 text-xs gap-1.5 text-text-faint hover:text-text-secondary" disabled={hideMut.isPending} onClick={() => { if (id && !hideMut.isPending) hideMut.mutate({ jobId: id, hide: true }) }} title="Take this job out of your lists. Jobs you hid keeps it.">
                  {hideMut.isPending ? "Hiding…" : "Hide job"}
                </Button>
              )}
              {!application && (
                <Button variant="outline" size="sm" className="h-8 text-xs gap-1.5" disabled={saveMut.isPending || saveMut.isSuccess}
                  onClick={() => { if (id) saveMut.mutate(id) }} title="Add to the Saved column of your Applications board">
                  {saveMut.isSuccess ? "Saved to Applications" : saveMut.isPending ? "Saving…" : "Save to Applications"}
                </Button>
              )}
              {(!application || ["DISCOVERED", "PREPARING", "READY_TO_APPLY"].includes(application.current_state)) && (
                <Button variant="outline" size="sm" className="h-8 text-xs" disabled={applied.isPending} onClick={() => { if (id) applied.mutate(id) }}>
                  {applied.isPending ? "Saving…" : "I've applied"}
                </Button>
              )}
              {application && (
                <Link to={`/applications/${application.id}`}>
                  <Button variant="secondary" size="sm" className="h-8 text-xs">
                    Open your application
                  </Button>
                </Link>
              )}
            </div>
          </Card>
        </div>

        {/* Application Status (Phase 26) */}
        <div className="rounded-xl border border-border bg-surface p-5">
          <div className="text-[11px] font-medium uppercase tracking-wider text-text-muted">Application</div>
          <div className="mt-2 flex items-center gap-2">
            <span className={`rounded-md px-2 py-1 text-xs font-medium border ${!appStatus ? "bg-white/[0.04] text-text-faint border-border" : appStatus.state==="APPLIED" ? "bg-green/[0.08] text-green border-green/20" : appStatus.state==="READY_TO_APPLY" ? "bg-accent/[0.08] text-accent border-accent/20" : "bg-white/[0.04] text-text-secondary border-border"}`}>{appStateLabel}</span>
            {appStatus?.applied_at && <span className="text-xs text-text-faint">Applied on {new Date(appStatus.applied_at).toLocaleDateString()}</span>}
            {appStatus?.updated_at && appStatus.state!=="APPLIED" && <span className="text-xs text-text-faint">Updated {new Date(appStatus.updated_at).toLocaleDateString()}</span>}
          </div>
          {!appStatus && <p className="mt-2 text-xs text-text-faint">Press Prepare application for a letter and resume, or I've applied if you already have.</p>}
          {appStatus?.state==="APPLIED" && <p className="mt-2 text-xs text-text-muted">You have already applied to this job.</p>}
                  </div>

        <AskAboutJob jobId={job.id} />

        <JobContactCard jobId={job.id} company={sanitizeCompany(job.company)} />

        {/* 2-Column Intelligence Grid */}
        <div className="grid grid-cols-1 md:grid-cols-2 gap-6">

          {/* Match Score & Priority Breakdown */}
          <div className="rounded-xl border border-border bg-bg-secondary p-5 space-y-3">
            <div className="text-[11px] font-medium uppercase tracking-wider text-text-muted">How well it fits</div>
            <MatchScore score={job.fit_score ?? match?.final_score} label="Fit" showBar={true} size="lg" />
            {match?.explanation && (
              <div className="text-xs text-text-secondary leading-relaxed bg-white/[0.01] p-3 rounded-lg border border-border/40">
                <FormattedText content={match.explanation} />
              </div>
            )}
          </div>

          {/* Recommended Reasons & Gaps */}
          <div className="rounded-xl border border-border bg-bg-secondary p-5 space-y-4">
            <div className="text-[11px] font-medium uppercase tracking-wider text-text-muted">Your skills and this job</div>
            <EvidenceList
              items={[
                ...(match?.matched_skills || match?.skills_to_highlight || []).map((s: string) => ({ label: s, status: "satisfied" as const })),
                ...(match?.missing_skills || []).map((s: string) => ({ label: s, status: "missing" as const })),
              ]}
            />
            {(!match?.matched_skills?.length && !match?.skills_to_highlight?.length && !match?.missing_skills?.length) && (
              <p className="text-xs text-text-faint">The post doesn't name any skills to compare.</p>
            )}
          </div>

        </div>

        {/* Opportunity Intelligence (Phase 16, informational only, subordinate to Match/Priority) */}
        <OpportunityIntelligenceSection jobId={job.id} />

        {/* Job Description Requirements */}
        <div className="rounded-xl border border-border bg-bg-secondary p-5 space-y-3">
          <div className="text-[11px] font-medium uppercase tracking-wider text-text-muted">From the post</div>
          <p className="text-xs text-text-secondary leading-relaxed whitespace-pre-wrap bg-black/20 p-4 rounded-lg border border-border/60 max-h-60 overflow-auto font-mono">
            {job.jd_text?.slice(0, 800) || "No job description text available."}
          </p>
        </div>


      </div>
    </>
  )
}

function OpportunityIntelligenceSection({ jobId }: { jobId: number }) {
  const { data, isLoading } = useQuery({
    queryKey: ["opportunity-intelligence", jobId],
    queryFn: () => fetchOpportunityIntelligence(jobId),
    retry: false,
  })
  if (isLoading) {
    return (
      <div className="rounded-xl border border-border bg-bg-secondary p-5 space-y-3">
        <div className="text-[11px] font-medium uppercase tracking-wider text-text-muted">Screening</div>
        <p className="text-xs text-text-faint">Looking at how strict the screening seems…</p>
      </div>
    )
  }
  if (!data) return null
  const rows = [
    { label: "Competition", signal: data.competition_intensity },
    { label: "Background Fit", signal: data.background_fit_sensitivity },
    { label: "Shortlisting", signal: data.shortlisting_strictness },
  ]
  const allUnknown = rows.every((r) => r.signal.level === "UNKNOWN")
  const short = data.shortlisting_strictness
  const bg = data.background_fit_sensitivity
  const comp = data.competition_intensity
  const whyItems = [
    ...((short && short.status === "DETERMINED" ? short.evidence : []) as Array<{ reason: string }>),
    ...((bg && bg.status === "DETERMINED" ? bg.evidence : []) as Array<{ reason: string }>),
    ...((comp && comp.status === "DETERMINED" ? comp.evidence : []) as Array<{ reason: string }>),
  ]
  return (
    <div className="rounded-xl border border-border bg-bg-secondary p-5 space-y-3">
      <div className="text-[11px] font-medium uppercase tracking-wider text-text-muted">Screening</div>
      <p className="text-[11px] text-text-faint">Shortlisting strictness estimates how restrictive the job&apos;s initial screening requirements appear to be.</p>
      {data.competition_intensity?.status === "DETERMINED" && (
        <p className="text-[11px] text-text-faint">Competition intensity is estimated from available job/context signals.</p>
      )}
      {data.competition_intensity?.status !== "DETERMINED" && !allUnknown && (
        <p className="text-[11px] text-text-faint">Not enough evidence to estimate competition.</p>
      )}
      <div className="space-y-1.5">
        {rows.map((r) => (
          <div key={r.label} className="flex items-center justify-between text-xs">
            <span className="text-text-muted">{r.label}</span>
            <span className="text-text-secondary">{r.signal.level === "UNKNOWN" ? "Can't tell" : r.signal.level.charAt(0) + r.signal.level.slice(1).toLowerCase()}</span>
          </div>
        ))}
      </div>
      {whyItems.length > 0 && (
        <div className="space-y-1 pt-1">
          <div className="text-[11px] text-text-muted">Why?</div>
          <ul className="list-disc pl-4 space-y-0.5">
            {whyItems.slice(0, 6).map((e, i) => (
              <li key={i} className="text-[11px] text-text-secondary">{e.reason}</li>
            ))}
          </ul>
        </div>
      )}
      {allUnknown && (
        <p className="text-[11px] text-text-faint">The post doesn't say enough to tell.</p>
      )}
    </div>
  )
}
