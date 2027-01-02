import { useEffect, useRef, useState } from "react"
import { Link, useNavigate, useParams } from "react-router-dom"
import { ArrowLeft, Briefcase, CalendarPlus, Copy, ExternalLink, GraduationCap } from "lucide-react"
import { useApplication, useApplicationTimeline, useMoveApplication, useRemoveApplication, useSaveDetails } from "@/hooks/use-applications"
import { useCreateInterview, useEndInterview, useFollowUps, useInterviews, useUpdateFollowUp, useWriteFollowUp } from "@/hooks/use-interviews"
import type { Application, BoardColumn } from "@/api/applications"
import type { FollowUp, Interview } from "@/api/interviews"
import { EndDialog } from "@/components/applications/end-dialog"
import { SentEmails } from "@/components/applications/sent-emails"
import { Topbar } from "@/components/layout/topbar"
import { Button, buttonVariants } from "@/components/ui/button"
import { LoadError } from "@/components/ui/load-error"
import { Skeleton } from "@/components/ui/skeleton"
import { ENDED, ROUNDS, STAGES, historyLine, stageLabel } from "@/lib/application-stages"
import { ago, calendarFile, dayAndTime } from "@/lib/dates"
import { errorReason, sanitizeCompany } from "@/lib/utils"
import { showDone, showError } from "@/store/toast-store"

const field = "h-10 w-full rounded-lg border border-border bg-white/[0.02] px-3 text-[13px] text-text-primary outline-none focus:border-accent/60 [color-scheme:dark]"
const label = "mb-1 block text-[13px] text-text-secondary"

function Section({ title, children, action }: { title: string; children: React.ReactNode; action?: React.ReactNode }) {
  return (
    <section className="space-y-4 rounded-xl border border-border bg-bg-secondary p-5">
      <div className="flex flex-wrap items-center justify-between gap-2"><h2 className="text-sm font-semibold">{title}</h2>{action}</div>
      {children}
    </section>
  )
}

export default function ApplicationDetailPage() {
  const { appId } = useParams()
  const id = appId ? parseInt(appId, 10) : null
  const { data: app, isLoading, isError, error, refetch } = useApplication(id)
  const top = <Topbar parent={{ to: "/opportunities", label: "Applications" }} title="Application" icon={<Briefcase className="h-4 w-4 text-text-muted" />} />

  if (isLoading) return <>{top}<div className="mx-auto w-full max-w-3xl space-y-4 p-6"><Skeleton className="h-32 w-full rounded-xl" /><Skeleton className="h-48 w-full rounded-xl" /></div></>
  if (!app) return (
    <>
      {top}
      <div className="mx-auto max-w-md space-y-3 p-12 text-center">
        {isError && (error as { response?: { status?: number } })?.response?.status !== 404 ? <LoadError what="this application" onRetry={() => refetch()} />
          : <p className="text-sm">This application isn't here any more.</p>}
        <Link to="/opportunities" className={buttonVariants({ variant: "outline", size: "sm" })}>Back to applications</Link>
      </div>
    </>
  )

  return (
    <>
      {top}
      <div className="w-full min-w-0 flex-1 overflow-y-auto p-4 sm:p-6">
        <div className="mx-auto max-w-3xl space-y-6">
          <Link to="/opportunities" className="inline-flex items-center gap-1.5 text-[13px] text-text-secondary hover:text-text-primary"><ArrowLeft className="h-3.5 w-3.5" aria-hidden /> Back to applications</Link>
          <Where app={app} />
          <Interviews app={app} />
          <Details key={app.id} app={app} />
          <FollowUps app={app} />
          {app.job_id && <Section title="Emails about this job"><SentEmails jobId={app.job_id} /></Section>}
          <History app={app} />
        </div>
      </div>
    </>
  )
}

/** What it is, where it stands, and the one thing to do next. */
function Where({ app }: { app: Application }) {
  const move = useMoveApplication()
  const remove = useRemoveApplication()
  const navigate = useNavigate()
  const [ending, setEnding] = useState(false)
  const [sure, setSure] = useState(false)
  const go = (column: BoardColumn, outcome?: string) => {
    if (column === "closed" && !outcome) return setEnding(true)
    const from = app.column
    move.mutate({ appId: app.id, column, outcome }, {
      onSuccess: () => showDone(`Moved to ${stageLabel(column)}.`, from === "closed" ? undefined : () => move.mutate({ appId: app.id, column: from })),
    })
  }
  const next: Partial<Record<BoardColumn, [BoardColumn, string]>> = { saved: ["applied", "I've applied"], applied: ["interview", "I got an interview"], interview: ["offer", "I got an offer"] }
  const step = next[app.column]
  const since = app.column === "saved" ? `Saved ${ago(app.created_at)}` : app.column === "applied" ? `Applied ${ago(app.submitted_at)}`
    : app.column === "closed" ? ENDED[app.outcome] ?? "Finished" : `Since ${dayAndTime(app.last_state_change_at).split(",")[0]}`
  const what = [app.job_title_snapshot, sanitizeCompany(app.company_snapshot)].filter(Boolean).join(" at ")

  return (
    <header className="space-y-4 rounded-xl border border-border bg-bg-secondary p-5">
      <div className="min-w-0">
        <h1 className="break-words text-lg font-semibold tracking-tight">{app.job_title_snapshot || "Application"}</h1>
        <p className="break-words text-[13px] text-text-secondary">{[sanitizeCompany(app.company_snapshot), app.location].filter(Boolean).join(" · ")}</p>
        <p className="mt-2 text-[13px]">{["saved", "applied"].includes(app.column) ? <span className="font-medium">{since}</span> : <><span className="font-medium">{stageLabel(app.column)}</span> <span className="text-text-secondary">· {since}</span></>}</p>
        {app.job_closed_at && app.column !== "closed" && <p className="mt-1 text-[13px] text-amber">The company has taken this job down.{app.column === "saved" ? " You probably can't apply any more." : " That can be normal after you apply."}</p>}
      </div>
      <div className="flex flex-wrap items-end gap-2">
        {app.column === "saved" && app.job_id && <Link to={`/studio/${app.job_id}`} className={buttonVariants({ variant: "secondary", size: "lg" })}>Prepare letter and resume</Link>}
        {step && <Button size="lg" disabled={move.isPending} onClick={() => go(step[0])}>{step[1]}</Button>}
        {app.column === "offer" && <Button size="lg" disabled={move.isPending} onClick={() => setEnding(true)}>Accept or decline</Button>}
        {app.url?.startsWith("http") && <a href={app.url} target="_blank" rel="noreferrer" className={buttonVariants({ variant: "secondary", size: "lg" })}>Open the post <ExternalLink className="h-3.5 w-3.5" aria-hidden /></a>}
        <label className="text-[13px] text-text-secondary">
          <span className="sr-only">Move to</span>
          <select value="" disabled={move.isPending} onChange={(e) => e.target.value && go(e.target.value as BoardColumn)} className={`${field} w-auto`}>
            <option value="">Move to…</option>
            {STAGES.filter((s) => s.key !== app.column).map((s) => <option key={s.key} value={s.key}>{s.label}</option>)}
          </select>
        </label>
        {app.column === "saved" && !sure && <Button size="lg" variant="ghost" onClick={() => setSure(true)}>Remove</Button>}
      </div>
      {sure && (
        <div className="flex flex-wrap items-center gap-2 rounded-lg border border-border p-3 text-[13px]">
          <span className="text-text-secondary">Remove this job and your notes on it?</span>
          <Button size="sm" variant="danger" disabled={remove.isPending} onClick={() => remove.mutate(app.id, { onSuccess: () => navigate("/opportunities") })}>Remove</Button>
          <Button size="sm" variant="ghost" onClick={() => setSure(false)}>Keep it</Button>
        </div>
      )}
      <EndDialog from={ending ? app.column : null} what={what || "This application"} onClose={() => setEnding(false)} onPick={(o) => { setEnding(false); go("closed", o) }} />
    </header>
  )
}

function Interviews({ app }: { app: Application }) {
  const { data, isError, refetch } = useInterviews(app.id)
  const create = useCreateInterview()
  const end = useEndInterview()
  const [adding, setAdding] = useState(false)
  const [stage, setStage] = useState("PHONE_SCREEN")
  const [when, setWhen] = useState("")
  const [notes, setNotes] = useState("")
  const ahead = (data ?? []).filter((i) => i.status === "SCHEDULED")
  const past = (data ?? []).filter((i) => i.status !== "SCHEDULED")
  const toCalendar = (i: Interview) => {
    const title = `${ROUNDS[i.stage] ?? "Interview"}: ${sanitizeCompany(app.company_snapshot) || "interview"}`
    const a = document.createElement("a")
    a.href = URL.createObjectURL(new Blob([calendarFile(i.scheduled_at!, title, [app.job_title_snapshot, i.notes].filter(Boolean).join("\n"))], { type: "text/calendar" }))
    a.download = "interview.ics"
    a.click()
    URL.revokeObjectURL(a.href)
  }

  return (
    <Section title="Interviews" action={<Link to={`/opportunities?tab=interview&appId=${app.id}`} className="inline-flex items-center gap-1.5 text-[13px] text-accent-sub hover:underline"><GraduationCap className="h-3.5 w-3.5" aria-hidden /> Practise questions</Link>}>
      {isError && <LoadError what="your interviews" onRetry={() => refetch()} />}
      {data && !data.length && !adding && <p className="text-[13px] text-text-secondary">None yet. Add one when they call, and For you will remind you of the day and time.</p>}
      {ahead.length > 0 && (
        <ul className="space-y-2">
          {ahead.map((i) => (
            <li key={i.id} className="space-y-3 rounded-lg border border-border p-3">
              <div>
                <p className="text-[14px] font-medium">{i.scheduled_at ? dayAndTime(i.scheduled_at) : "No date yet"}</p>
                <p className="text-[13px] text-text-secondary">{ROUNDS[i.stage] ?? "Interview"}</p>
                {i.notes && <p className="mt-1 whitespace-pre-wrap break-words text-[13px] text-text-secondary">{i.notes}</p>}
              </div>
              <div className="flex flex-wrap gap-2">
                {i.scheduled_at && <Button size="sm" variant="secondary" onClick={() => toCalendar(i)}><CalendarPlus className="h-3.5 w-3.5" aria-hidden /> Add to calendar</Button>}
                <Button size="sm" variant="secondary" disabled={end.isPending} onClick={() => end.mutate({ id: i.id, how: "done" })}>It's done</Button>
                <Button size="sm" variant="ghost" disabled={end.isPending} onClick={() => end.mutate({ id: i.id, how: "cancelled" })}>It was cancelled</Button>
              </div>
            </li>
          ))}
        </ul>
      )}
      {past.length > 0 && <ul className="space-y-1 text-[13px] text-text-secondary">{past.map((i) => <li key={i.id}>{ROUNDS[i.stage] ?? "Interview"}{i.scheduled_at && `, ${dayAndTime(i.scheduled_at)}`}: {i.status === "COMPLETED" ? "done" : "cancelled"}</li>)}</ul>}
      {adding ? (
        <form className="space-y-3 rounded-lg border border-border p-3" onSubmit={(e) => {
          e.preventDefault()
          if (create.isPending) return
          create.mutate({ appId: app.id, payload: { stage, scheduled_at: when ? new Date(when).toISOString() : null, notes: notes.trim() || undefined } },
            { onSuccess: () => { setAdding(false); setWhen(""); setNotes("") } })
        }}>
          <div className="grid gap-3 sm:grid-cols-2">
            <div><label htmlFor="iv-stage" className={label}>Round</label>
              <select id="iv-stage" value={stage} onChange={(e) => setStage(e.target.value)} className={field}>{Object.entries(ROUNDS).map(([k, v]) => <option key={k} value={k}>{v}</option>)}</select></div>
            <div><label htmlFor="iv-when" className={label}>Day and time</label><input id="iv-when" type="datetime-local" value={when} onChange={(e) => setWhen(e.target.value)} className={field} /></div>
          </div>
          <div><label htmlFor="iv-notes" className={label}>Link, address or who you'll meet (optional)</label><input id="iv-notes" value={notes} maxLength={500} onChange={(e) => setNotes(e.target.value)} className={field} /></div>
          {create.isError && <p role="alert" className="text-[13px] text-coral">Not added. {errorReason(create.error)}</p>}
          <div className="flex gap-2"><Button type="submit" size="md" disabled={create.isPending}>{create.isPending ? "Adding…" : "Add"}</Button><Button type="button" size="md" variant="ghost" onClick={() => setAdding(false)}>Cancel</Button></div>
        </form>
      ) : <Button size="md" variant="secondary" onClick={() => setAdding(true)}>Add an interview</Button>}
    </Section>
  )
}

function Details({ app }: { app: Application }) {
  const save = useSaveDetails(app.id)
  const [notes, setNotes] = useState(app.notes ?? "")
  const [deadline, setDeadline] = useState(app.deadline ?? "")
  const [pay, setPay] = useState(app.pay ?? "")
  const changed = notes.trim() !== (app.notes ?? "") || deadline !== (app.deadline ?? "") || pay.trim() !== (app.pay ?? "")
  // Typed words aren't lost to a closed tab without a question.
  useEffect(() => {
    if (!changed) return
    const ask = (e: BeforeUnloadEvent) => e.preventDefault()
    window.addEventListener("beforeunload", ask)
    return () => window.removeEventListener("beforeunload", ask)
  }, [changed])
  return (
    <Section title="Your notes">
      <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); if (changed) save.mutate({ notes, deadline: deadline || null, pay }) }}>
        <div><label htmlFor="d-notes" className={label}>Notes</label>
          <textarea id="d-notes" rows={4} maxLength={5000} value={notes} onChange={(e) => setNotes(e.target.value)} placeholder="Who you spoke to, what to ask, what they said" className={`${field} h-auto py-2 leading-relaxed placeholder:text-text-faint`} /></div>
        <div className="grid gap-3 sm:grid-cols-2">
          <div><label htmlFor="d-deadline" className={label}>{app.column === "saved" ? "Apply by" : "Answer by"}</label><input id="d-deadline" type="date" value={deadline} onChange={(e) => setDeadline(e.target.value)} className={field} /></div>
          <div><label htmlFor="d-pay" className={label}>Pay</label><input id="d-pay" value={pay} maxLength={100} onChange={(e) => setPay(e.target.value)} placeholder="6 LPA" className={`${field} placeholder:text-text-faint`} /></div>
        </div>
        {save.isError && <p role="alert" className="text-[13px] text-coral">Not saved. {errorReason(save.error)}</p>}
        <div className="flex items-center gap-3"><Button type="submit" size="md" disabled={!changed || save.isPending}>{save.isPending ? "Saving…" : "Save"}</Button>
          <span role="status" className="text-[13px] text-text-secondary">{changed ? "Not saved yet" : save.isSuccess ? "Saved" : ""}</span></div>
      </form>
    </Section>
  )
}

function FollowUps({ app }: { app: Application }) {
  const { data, isError, refetch } = useFollowUps(app.id)
  const write = useWriteFollowUp()
  const open = (data ?? []).filter((f) => !["SENT", "CANCELLED"].includes(f.status))
  const sent = (data ?? []).filter((f) => f.status === "SENT")
  if (app.column === "saved" && !open.length && !sent.length) return null  // nobody to follow up with yet
  return (
    <Section title="Follow-ups">
      {isError && <LoadError what="your follow-ups" onRetry={() => refetch()} />}
      {data && !open.length && !sent.length && <p className="text-[13px] text-text-secondary">If you hear nothing for about a week, a short message helps. Applyr writes a first version for you to edit and send yourself.</p>}
      {open.map((f) => <FollowUpText key={f.id} f={f} />)}
      {sent.map((f) => (
        <details key={f.id} className="rounded-lg border border-border p-3 text-[13px]">
          <summary className="cursor-pointer">Sent {dayAndTime(f.sent_at)}</summary>
          <p className="mt-2 whitespace-pre-wrap break-words text-text-secondary">{f.message_preview || "The text wasn't kept."}</p>
        </details>
      ))}
      {data && !open.length && <Button size="md" variant="secondary" disabled={write.isPending} onClick={() => write.mutate(app.id)}>{write.isPending ? "Writing…" : sent.length ? "Write another" : "Write a follow-up"}</Button>}
    </Section>
  )
}

function FollowUpText({ f }: { f: FollowUp }) {
  const update = useUpdateFollowUp()
  const [text, setText] = useState(f.message_preview ?? "")
  const saved = useRef(f.message_preview ?? "")
  const put = (status?: "SENT" | "CANCELLED", then?: () => void) => update.mutate({ id: f.id, message: text, status }, { onSuccess: () => { saved.current = text; then?.() } })
  const copy = async () => {
    try { await navigator.clipboard.writeText(text); showDone("Copied. Paste it into your email or LinkedIn.") } catch { showError("Couldn't copy it. Select the text and copy it yourself.") }
  }
  return (
    <div className="space-y-3">
      <div><label htmlFor={`f-${f.id}`} className={label}>Your message</label>
        <textarea id={`f-${f.id}`} rows={9} maxLength={2000} value={text} onChange={(e) => setText(e.target.value)} onBlur={() => { if (text !== saved.current) put() }} className={`${field} h-auto py-2 leading-relaxed`} /></div>
      {update.isError && <p role="alert" className="text-[13px] text-coral">Not saved. {errorReason(update.error)}</p>}
      <div className="flex flex-wrap gap-2">
        <Button size="md" variant="secondary" disabled={!text.trim()} onClick={copy}><Copy className="h-3.5 w-3.5" aria-hidden /> Copy</Button>
        <a href={`https://mail.google.com/mail/?view=cm&fs=1&su=${encodeURIComponent(f.subject ?? "")}&body=${encodeURIComponent(text)}`} target="_blank" rel="noreferrer" className={buttonVariants({ variant: "secondary", size: "md" })}>Open in Gmail</a>
        <Button size="md" disabled={!text.trim() || update.isPending} onClick={() => put("SENT", () => showDone("Marked as sent."))}>I sent it</Button>
        <Button size="md" variant="ghost" disabled={update.isPending} onClick={() => put("CANCELLED")}>Throw away</Button>
      </div>
      <p className="text-[12px] text-text-secondary">Applyr doesn't send this one. Send it yourself, then press I sent it.</p>
    </div>
  )
}

function History({ app }: { app: Application }) {
  const { data, isError, refetch } = useApplicationTimeline(app.id)
  const rows = (data ?? []).map((e: any) => ({ id: e.id, text: historyLine(e), at: e.timestamp })).filter((r) => r.text)
  return (
    <Section title="What happened">
      {isError ? <LoadError what="the history" onRetry={() => refetch()} /> : (
        <ol className="space-y-2 text-[13px]">
          {rows.map((r) => <li key={r.id} className="flex flex-wrap justify-between gap-x-4"><span>{r.text}</span><span className="text-text-secondary">{dayAndTime(r.at)}</span></li>)}
        </ol>
      )}
    </Section>
  )
}
