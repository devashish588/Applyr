import { useParams, useNavigate, Link } from "react-router-dom"
import { useQuery } from "@tanstack/react-query"
import { useJobDetail, useHideJob } from "@/hooks/use-jobs"
import { fetchOpportunityIntelligence } from "@/api/opportunity"
import { useApplications, useCreateApplication } from "@/hooks/use-applications"
import { FoundOn } from "@/components/jobs/found-on"
import { JobSources } from "@/components/jobs/job-sources"
import { AskAboutJob } from "@/components/jobs/ask-about-job"
import { Topbar } from "@/components/layout/topbar"
import { Card, CardContent, CardHeader, CardTitle } from "@/components/ui/card"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { Skeleton } from "@/components/ui/skeleton"
import { PriorityBadge } from "@/components/ui/priority-badge"
import { MatchScore } from "@/components/ui/match-score"
import { EvidenceList } from "@/components/ui/evidence-list"
import { FormattedText } from "@/components/ui/formatted-text"
import { getNextActionForJob } from "@/lib/next-action"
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
  const { data, isLoading, isError } = useJobDetail(id)
  const job: any = (data as any)?.job || (data as any)
  const hookMatch: any = (data as any)?.match
  const { data: apps } = useApplications()
  const application = apps?.find((a: any) => a.job_id === id) || null
  const next = job ? getNextActionForJob(job, application) : null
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
        <p className="text-sm text-text-primary">Job detail record unavailable.</p>
        <Button size="sm" variant="outline" onClick={() => navigate(-1)}>Back to Discover</Button>
      </div>
    </>
  )

  const match = hookMatch || (job.match_details_json ? (() => { try { return JSON.parse(job.match_details_json) } catch { return null } })() : null)
  const priority = (job as any).priority_tier || (job as any).priority || hookMatch?.priority_tier
  const appStatus: any = (job as any).application_status || null
  const appStateLabel = (() => {
    if (!appStatus) return "Not Applied"
    const s = String(appStatus.state)
    const map: Record<string,string> = { PREPARING:"Preparing", READY_TO_APPLY:"Ready to Apply", APPLIED:"✓ Applied", SCREENING:"Screening", INTERVIEW:"Interview", FINAL:"Final", OFFER:"Offer", CLOSED:"Closed", DISCOVERED:"Discovered" }
    return map[s] || s
  })()

  return (
    <>
      <Topbar parent={{ to: "/discover", label: "Jobs" }} title="Job" icon={<Target className="h-4 w-4 text-text-muted" />} />
      <div className="flex-1 overflow-y-auto p-6 max-w-4xl mx-auto space-y-6">

        {/* Back Navigation & Main Card */}
        <div className="space-y-4">
          <Button
            variant="ghost"
            size="sm"
            onClick={() => navigate(-1)}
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
                <PriorityBadge tier={priority || derivePriority(job.fit_score)} size="md" />
                {job.freshness_state && <Badge variant="outline">{job.freshness_state}</Badge>}
                {job.is_duplicate_of && <Badge variant="neutral">Linked Duplicate</Badge>}
              </div>
            </div>

            <div className="flex flex-wrap gap-2 pt-2 border-t border-border/40">
              {job.url && (
                <a href={job.url} target="_blank" rel="noreferrer">
                  <Button variant="outline" size="sm" className="h-8 text-xs gap-1.5">
                    <ExternalLink className="h-3.5 w-3.5" /> Posting Link
                  </Button>
                </a>
              )}
              <Link to={`/studio/${job.id}`}>
                <Button size="sm" className="h-8 text-xs gap-1.5">
                  <Sparkles className="h-3.5 w-3.5" /> Prepare Application in Studio
                </Button>
              </Link>
              {isHidden ? (
                <Button variant="outline" size="sm" className="h-8 text-xs gap-1.5" disabled={hideMut.isPending} onClick={() => { if (id && !hideMut.isPending) hideMut.mutate({ jobId: id, hide: false }) }}>
                  {hideMut.isPending ? "Restoring…" : "Restore to discovery"}
                </Button>
              ) : (
                <Button variant="ghost" size="sm" className="h-8 text-xs gap-1.5 text-text-faint hover:text-text-secondary" disabled={hideMut.isPending} onClick={() => { if (id && !hideMut.isPending) hideMut.mutate({ jobId: id, hide: true }) }} title="Hide job from active discovery (reversible)">
                  {hideMut.isPending ? "Hiding…" : "Hide job"}
                </Button>
              )}
              {!application && (
                <Button variant="outline" size="sm" className="h-8 text-xs gap-1.5" disabled={saveMut.isPending || saveMut.isSuccess}
                  onClick={() => { if (id) saveMut.mutate(id) }} title="Add to the Saved column of your Applications board">
                  {saveMut.isSuccess ? "Saved to Applications" : saveMut.isPending ? "Saving…" : "Save to Applications"}
                </Button>
              )}
              {application && (
                <Link to={`/applications/${application.id}`}>
                  <Button variant="secondary" size="sm" className="h-8 text-xs">
                    View Active Application
                  </Button>
                </Link>
              )}
            </div>
          </Card>
        </div>

        {/* Next Action Banner */}
        {next && (
          <div className="rounded-xl border border-accent/30 bg-accent/[0.03] p-4 text-xs flex items-center justify-between">
            <div>
              <span className="font-semibold text-accent block">Recommended Action: {next.label}</span>
              <span className="text-text-muted">{next.description}</span>
            </div>
          </div>
        )}

        {/* Application Status (Phase 26) */}
        <div className="rounded-xl border border-border bg-surface p-5">
          <div className="text-[11px] font-medium uppercase tracking-wider text-text-muted">Application</div>
          <div className="mt-2 flex items-center gap-2">
            <span className={`rounded-md px-2 py-1 text-xs font-medium border ${!appStatus ? "bg-white/[0.04] text-text-faint border-border" : appStatus.state==="APPLIED" ? "bg-green/[0.08] text-green border-green/20" : appStatus.state==="READY_TO_APPLY" ? "bg-accent/[0.08] text-accent border-accent/20" : "bg-white/[0.04] text-text-secondary border-border"}`}>{appStateLabel}</span>
            {appStatus?.applied_at && <span className="text-xs text-text-faint">Applied on {new Date(appStatus.applied_at).toLocaleDateString()}</span>}
            {appStatus?.updated_at && appStatus.state!=="APPLIED" && <span className="text-xs text-text-faint">Updated {new Date(appStatus.updated_at).toLocaleDateString()}</span>}
          </div>
          {!appStatus && <p className="mt-2 text-xs text-text-faint">No application yet — use Studio to prepare.</p>}
          {appStatus?.state==="APPLIED" && <p className="mt-2 text-xs text-text-muted">You have already applied to this job. Opening the same canonical job again will keep this state.</p>}
          {appStatus?.state==="READY_TO_APPLY" && <p className="mt-2 text-xs text-text-muted">Ready to send — check Applications for the draft.</p>}
        </div>

        <AskAboutJob jobId={job.id} />

        <JobContactCard jobId={job.id} company={sanitizeCompany(job.company)} />

        {/* 2-Column Intelligence Grid */}
        <div className="grid grid-cols-1 md:grid-cols-2 gap-6">

          {/* Match Score & Priority Breakdown */}
          <div className="rounded-xl border border-border bg-bg-secondary p-5 space-y-3">
            <div className="text-[11px] font-medium uppercase tracking-wider text-text-muted">Compatibility Audit</div>
            <MatchScore score={match?.final_score ?? job.fit_score} label="Overall Fit" showBar={true} size="lg" />
            {match?.explanation && (
              <div className="text-xs text-text-secondary leading-relaxed bg-white/[0.01] p-3 rounded-lg border border-border/40">
                <FormattedText content={match.explanation} />
              </div>
            )}
          </div>

          {/* Recommended Reasons & Gaps */}
          <div className="rounded-xl border border-border bg-bg-secondary p-5 space-y-4">
            <div className="text-[11px] font-medium uppercase tracking-wider text-text-muted">Skill Alignment & Gaps</div>
            <EvidenceList
              items={[
                ...(match?.matched_skills || match?.skills_to_highlight || []).map((s: string) => ({ label: s, status: "satisfied" as const })),
                ...(match?.missing_skills || []).map((s: string) => ({ label: s, status: "missing" as const })),
              ]}
            />
            {(!match?.matched_skills?.length && !match?.skills_to_highlight?.length && !match?.missing_skills?.length) && (
              <p className="text-xs text-text-faint">No detailed skill alignment data available yet.</p>
            )}
          </div>

        </div>

        {/* Opportunity Intelligence (Phase 16, informational only, subordinate to Match/Priority) */}
        <OpportunityIntelligenceSection jobId={job.id} />

        {/* Job Description Requirements */}
        <div className="rounded-xl border border-border bg-bg-secondary p-5 space-y-3">
          <div className="text-[11px] font-medium uppercase tracking-wider text-text-muted">Role Description Snippet</div>
          <p className="text-xs text-text-secondary leading-relaxed whitespace-pre-wrap bg-black/20 p-4 rounded-lg border border-border/60 max-h-60 overflow-auto font-mono">
            {job.jd_text?.slice(0, 800) || "No job description text available."}
          </p>
        </div>

        {application && (
          <div className="rounded-xl border border-border bg-bg-secondary p-4 text-xs flex justify-between items-center">
            <span className="text-text-muted">Application Record Status:</span>
            <span className="font-semibold text-accent">{application.current_state} {application.final_outcome ? `· ${application.final_outcome}` : ""}</span>
          </div>
        )}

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
        <div className="text-[11px] font-medium uppercase tracking-wider text-text-muted">Opportunity Intelligence</div>
        <p className="text-xs text-text-faint">Loading opportunity context…</p>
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
      <div className="text-[11px] font-medium uppercase tracking-wider text-text-muted">Opportunity Intelligence</div>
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
            <span className="font-mono text-text-faint">{r.signal.level}</span>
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
        <p className="text-[11px] text-text-faint">Opportunity intelligence is not yet available.</p>
      )}
    </div>
  )
}
