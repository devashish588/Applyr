import { Link } from "react-router-dom"
import { dayAndTime } from "@/lib/dates"
import { useQuery } from "@tanstack/react-query"
import { CalendarClock, ChevronRight, Clock, Home, MapPin, MailWarning, Reply, Rocket, Search, Send } from "lucide-react"
import { Topbar } from "@/components/layout/topbar"
import { FollowUpsCard } from "@/components/today/follow-ups-card"
import { TodayShortlist } from "@/components/today/today-shortlist"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { fetchComingUp, type ComingUp } from "@/api/coming-up"
import { fetchContactQueue, type QueuedContact } from "@/api/contacts"
import { fetchFunded } from "@/api/funded"
import { fetchOnboarding } from "@/api/onboarding"
import { useAuth } from "@/hooks/use-auth"
import { useFollowUps } from "@/hooks/use-followups"
import { usePipeline } from "@/hooks/use-pipeline"
import { useToday } from "@/hooks/use-today"
import { sanitizeCompany, shortDate } from "@/lib/utils"

interface Todo { icon: React.ElementType; text: string; to: string; action: string }

const n = (count: number, one: string, many = `${one}s`) => `${count} ${count === 1 ? one : many}`

/** What is worth doing today: people first, then dates, then jobs. */
export default function ForYouPage() {
  const name = useAuth().data?.user?.name?.split(" ")[0]
  const today = useToday()
  const mail = useFollowUps()
  const queue = useQuery({ queryKey: ["contactQueue"], queryFn: fetchContactQueue })
  const ahead = useQuery({ queryKey: ["coming-up"], queryFn: fetchComingUp })
  const setup = useQuery({ queryKey: ["onboarding"], queryFn: fetchOnboarding })
  const { start, isRunning } = usePipeline()

  const f = mail.data
  const ready = queue.data?.length ?? 0
  const interviews = ahead.data?.interviews ?? []
  const maybe: (Todo | null)[] = [
    f?.replies.length ? { icon: Reply, text: `${n(f.replies.length, "person", "people")} replied to you`, to: "#replies", action: "See replies" } : null,
    interviews.length ? { icon: CalendarClock, text: `${n(interviews.length, "interview")} coming up`, to: "#dates", action: "See dates" } : null,
    ready ? { icon: Send, text: `${n(ready, "job")} with someone to write to`, to: "/network", action: "Write to them" } : null,
    f?.follow_ups_due.length ? { icon: Clock, text: `${n(f.follow_ups_due.length, "email")} with no reply in 5 days`, to: "#replies", action: "Follow up" } : null,
    f?.not_sent.length ? { icon: MailWarning, text: `${n(f.not_sent.length, "email")} drafted but not sent`, to: "#replies", action: "Finish" } : null,
    ahead.data?.walk_ins.length ? { icon: MapPin, text: `${n(ahead.data.walk_ins.length, "walk-in")} you could go to`, to: "#dates", action: "See dates" } : null,
  ]
  const todos = maybe.filter((t): t is Todo => !!t)
  const loading = mail.isLoading || queue.isLoading || ahead.isLoading
  const unread = [mail.isError && "emails", queue.isError && "contacts", ahead.isError && "dates"].filter(Boolean)
  const newJobs = today.data?.new_today ?? 0

  return (
    <>
      <Topbar title="For you" icon={<Home className="h-4 w-4" />} links={[{ to: "/progress", label: "Your progress" }, { to: "/analytics", label: "Analytics" }, { to: "/copilot", label: "Career Copilot" }]} />
      <div className="flex-1 overflow-y-auto p-4 sm:p-6">
        <div className="mx-auto max-w-3xl space-y-8">
          <header>
            <h1 className="text-[20px] font-semibold tracking-tight">{name ? `Hi ${name}` : "Hi there"}</h1>
            <p className="mt-0.5 text-[13px] text-text-secondary">
              {new Date().toLocaleDateString("en-GB", { weekday: "long", day: "numeric", month: "long" })}
              {newJobs > 0 && ` · ${n(newJobs, "new job")} for you since yesterday`}
            </p>
          </header>

          {setup.data && setup.data.step !== "done" && (
            <Notice to="/welcome" action={setup.data.step === "resume" ? "Add your resume" : "Check your details"}>
              Applyr can't match jobs to you yet. {setup.data.step === "resume" ? "It needs your resume." : "It needs your roles and places."}
            </Notice>
          )}
          {setup.data?.step === "done" && !setup.data.ai_ready && (
            <Notice to="/settings" action="Add a key">Your jobs have basic scores. Add an AI key for better ones, and for letters written for each job.</Notice>
          )}

          <section aria-labelledby="todo-title">
            <h2 id="todo-title" className="mb-2 text-[15px] font-medium tracking-tight">To do</h2>
            {todos.length ? (
              <ul className="divide-y divide-border overflow-hidden rounded-xl border border-border bg-surface">
                {todos.map((t) => <TodoRow key={t.text} {...t} />)}
              </ul>
            ) : (
              <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-border bg-surface p-4">
                <p className="text-[13px] text-text-secondary">{loading ? "Checking your emails and dates…" : unread.length ? `Couldn't check your ${unread.join(" and ")}.` : "Nobody is waiting for you. A good time to look for new jobs."}</p>
                {!loading && (unread.length > 0
                  ? <Button size="sm" variant="secondary" onClick={() => { mail.refetch(); queue.refetch(); ahead.refetch() }}>Try again</Button>
                  : <Button size="sm" onClick={start} disabled={isRunning} className="gap-1.5"><Search className="h-3.5 w-3.5" aria-hidden />{isRunning ? "Searching…" : "Find new jobs"}</Button>)}
              </div>
            )}
          </section>

          {ready > 0 && <ReadyToWrite queue={queue.data!} />}
          <TodayShortlist />
          <Dates ahead={ahead.data} />
          <JustFunded />
          <FollowUpsCard />
        </div>
      </div>
    </>
  )
}

function TodoRow({ icon: Icon, text, to, action }: Todo) {
  const inner = (
    <>
      <Icon className="h-4 w-4 shrink-0 text-accent-sub" aria-hidden />
      <span className="min-w-0 flex-1 text-[14px] text-text-primary">{text}</span>
      <span className="flex shrink-0 items-center gap-1 text-[12px] font-medium text-accent-sub">{action}<ChevronRight className="h-3.5 w-3.5" aria-hidden /></span>
    </>
  )
  const cls = "flex min-h-[48px] items-center gap-3 px-4 py-2.5 transition hover:bg-white/[0.02]"
  return <li>{to.startsWith("#") ? <a href={to} className={cls}>{inner}</a> : <Link to={to} className={cls}>{inner}</Link>}</li>
}

function Notice({ to, action, children }: { to: string; action: string; children: React.ReactNode }) {
  return (
    <div className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber/20 bg-amber/[0.05] p-4">
      <p className="text-[13px] text-text-primary">{children}</p>
      <Link to={to} className="rounded-lg border border-border px-3 py-1.5 text-[12px] font-medium text-text-primary hover:border-border-hover">{action}</Link>
    </div>
  )
}

function Head({ id, title, to, all }: { id: string; title: string; to?: string; all?: string }) {
  return (
    <div className="mb-2 flex items-end justify-between gap-3">
      <h2 id={id} className="text-[15px] font-medium tracking-tight">{title}</h2>
      {to && <Link to={to} className="text-[12px] font-medium text-accent-sub hover:underline">{all}</Link>}
    </div>
  )
}

const listCls = "divide-y divide-border overflow-hidden rounded-xl border border-border bg-surface"
const rowCls = "flex items-center justify-between gap-3 px-4 py-3 transition hover:bg-white/[0.02]"

function ReadyToWrite({ queue }: { queue: QueuedContact[] }) {
  const who = (q: QueuedContact) => q.result?.contact?.name ?? (q.result?.fallback?.inbox ? "their hiring inbox" : "people on LinkedIn")
  return (
    <section aria-labelledby="ready-title">
      <Head id="ready-title" title="Ready to write to" to="/network" all={queue.length > 3 ? `All ${queue.length}` : "Open"} />
      <ul className={listCls}>
        {queue.slice(0, 3).map((q) => (
          <li key={q.id}>
            <Link to="/network" className={rowCls}>
              <span className="min-w-0">
                <span className="block truncate text-[14px] font-medium">{who(q)}</span>
                <span className="block truncate text-[12px] text-text-secondary">{q.saved_job.title} at {sanitizeCompany(q.saved_job.company)}</span>
              </span>
              {q.saved_job.fit_score != null && <Badge variant={q.saved_job.fit_score >= 80 ? "green" : "blue"}>Fit {q.saved_job.fit_score}</Badge>}
            </Link>
          </li>
        ))}
      </ul>
    </section>
  )
}

const STAGES: Record<string, string> = {
  PHONE_SCREEN: "Phone screen", TECHNICAL: "Technical interview", BEHAVIORAL: "Behavioural interview",
  MANAGER: "Interview with the manager", PANEL: "Panel interview", FINAL: "Final interview", OTHER: "Interview",
}

/** A date saved without a time must not slip a day in another time zone. */
const day = (iso: string) => new Date(iso.length === 10 ? `${iso}T00:00:00` : iso).toLocaleDateString("en-GB", { weekday: "short", day: "numeric", month: "short" })

function Dates({ ahead }: { ahead?: ComingUp }) {
  if (!ahead || !(ahead.interviews.length + ahead.walk_ins.length)) return null
  return (
    <section id="dates" aria-labelledby="dates-title" className="scroll-mt-4">
      <Head id="dates-title" title="Interviews and walk-ins" />
      <ul className={listCls}>
        {ahead.interviews.map((i) => (
          <li key={`i${i.id}`}>
            <Link to={`/applications/${i.application_id}`} className={rowCls}>
              <span className="min-w-0">
                <span className="block truncate text-[14px] font-medium">{STAGES[i.stage] ?? "Interview"}: {sanitizeCompany(i.company)}</span>
                <span className="block truncate text-[12px] text-text-secondary">{i.title}</span>
              </span>
              <span className="shrink-0 text-[12px] font-medium text-text-primary">{dayAndTime(i.scheduled_at)}</span>
            </Link>
          </li>
        ))}
        {ahead.walk_ins.map((w) => (
          <li key={`w${w.id}`}>
            <Link to={`/jobs/${w.id}`} className={rowCls}>
              <span className="min-w-0">
                <span className="block truncate text-[14px] font-medium">{w.title}</span>
                <span className="block truncate text-[12px] text-text-secondary">{[sanitizeCompany(w.company), w.location].filter(Boolean).join(" · ")}</span>
              </span>
              <span className="shrink-0 text-[12px] font-medium text-text-primary">{day(w.on)}{w.until !== w.on && ` to ${day(w.until)}`}</span>
            </Link>
          </li>
        ))}
      </ul>
    </section>
  )
}

function JustFunded() {
  const { data } = useQuery({ queryKey: ["funded", 168], queryFn: () => fetchFunded(168), staleTime: 300000 })
  if (!data?.rounds.length) return null
  return (
    <section aria-labelledby="funded-title">
      <Head id="funded-title" title="Startups that just raised money" to="/discover?tab=funded" all={`All ${data.rounds.length}`} />
      <ul className={listCls}>
        {data.rounds.slice(0, 3).map((r) => (
          <li key={r.id}>
            <Link to="/discover?tab=funded" className={rowCls}>
              <span className="flex min-w-0 items-center gap-3">
                <Rocket className="h-4 w-4 shrink-0 text-text-secondary" aria-hidden />
                <span className="min-w-0">
                  <span className="block truncate text-[14px] font-medium">{r.company}</span>
                  <span className="block truncate text-[12px] text-text-secondary">{[r.founders[0], r.city, shortDate(r.announced_at)].filter(Boolean).join(" · ")}</span>
                </span>
              </span>
              <Badge variant={r.amount ? "green" : "neutral"}>{r.amount ?? "Amount not stated"}</Badge>
            </Link>
          </li>
        ))}
      </ul>
    </section>
  )
}
