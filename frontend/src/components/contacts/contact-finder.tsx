import { useEffect, useRef, useState } from "react"
import { useMarkApplied } from "@/hooks/use-applications"
import { Link } from "react-router-dom"
import { useQuery, useQueryClient } from "@tanstack/react-query"
import {
  AlertTriangle, CheckCircle2, Copy, ExternalLink, Flag, Mail, RefreshCw, Search, Send, ShieldCheck, UserRound,
} from "lucide-react"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import {
  apiError, createDraft, fetchContactQueue, keepOnLeaving, getContactSearch, latestContactSearch, reportContact, sendOutreach, startContactSearch, updateOutreach,
  type ContactEmail, type ContactResult, type Draft, type EmailStatus, type FoundContact, type LinkedInLink, type QueuedContact, type SearchInput,
} from "@/api/contacts"

const fieldCls = "h-8 w-full rounded-lg border border-border bg-white/[0.02] px-2.5 text-xs text-text-primary outline-none placeholder:text-text-faint focus:border-accent/60"

const STATUS: Record<EmailStatus, { label: string; variant: "green" | "amber" | "red" }> = {
  published: { label: "Published", variant: "green" },
  verified: { label: "Verified", variant: "green" },
  unconfirmed: { label: "Unconfirmed", variant: "amber" },
  invalid: { label: "Invalid", variant: "red" },
}

function hostOf(url: string) {
  try { return new URL(url).hostname.replace(/^www\./, "") } catch { return url }
}

/** Runs a search and polls it until it finishes. */
function useContactSearch(jobId?: number) {
  const [searchId, setSearchId] = useState<string | null>(null)
  const [starting, setStarting] = useState(false)
  const [startError, setStartError] = useState<string | null>(null)

  const latest = useQuery({
    queryKey: ["contactSearchLatest", jobId],
    queryFn: () => latestContactSearch(jobId as number),
    enabled: !!jobId && !searchId,
    retry: false,
  })
  const live = useQuery({
    queryKey: ["contactSearch", searchId],
    queryFn: () => getContactSearch(searchId as string),
    enabled: !!searchId,
    refetchInterval: (q) => (q.state.data?.status === "running" || !q.state.data ? 1500 : false),
  })

  const start = async (input: SearchInput) => {
    setStarting(true)
    setStartError(null)
    try {
      const { id } = await startContactSearch(input)
      setSearchId(id)
    } catch (e) {
      setStartError(apiError(e, "Couldn't start the search."))
    } finally {
      setStarting(false)
    }
  }
  const search = searchId ? live.data : latest.data
  return { search, start, starting, startError, running: starting || search?.status === "running" }
}

export function EmailRow({ email }: { email: ContactEmail }) {
  const s = STATUS[email.status]
  return (
    <div className="rounded-lg border border-border bg-white/[0.02] px-3 py-2 space-y-1">
      <div className="flex flex-wrap items-center gap-2">
        <Mail className="h-3.5 w-3.5 text-text-muted" aria-hidden />
        <span className="text-xs font-medium text-text-primary break-all">{email.email}</span>
        <Badge variant={s.variant} status="dot">{s.label}</Badge>
      </div>
      <p className="text-[11px] text-text-muted">{email.status_text}{email.note ? ` (${email.note})` : ""}.</p>
      <p className="text-[11px] text-text-faint">How: {email.source} · checked {new Date(email.checked_at).toLocaleDateString()}</p>
    </div>
  )
}

function DraftPanel({ contactId, onClose }: { contactId: number; onClose: () => void }) {
  const [draft, setDraft] = useState<Draft | null>(null)
  const [subject, setSubject] = useState("")
  const [body, setBody] = useState("")
  const [error, setError] = useState<string | null>(null)
  const [busy, setBusy] = useState(true)
  const [sent, setSent] = useState<string | null>(null)
  const [sending, setSending] = useState(false)
  const qc = useQueryClient()
  const applied = useMarkApplied()
  const started = useRef(false)
  const saved = useRef({ subject: "", body: "" })
  const latest = useRef({ id: 0, subject: "", body: "", done: false })
  useEffect(() => { latest.current = { id: draft?.outreach_id ?? 0, subject, body, done: !!sent || sending } })

  const write = (again: boolean) => {
    setBusy(true)
    setError(null)
    createDraft(contactId, again)
      .then((d) => { saved.current = { subject: d.subject, body: d.body }; setDraft(d); setSubject(d.subject); setBody(d.body) })
      .catch((e) => setError(apiError(e, "Couldn't write a draft.")))
      .finally(() => setBusy(false))
  }
  /** Keep what was typed, so closing the panel or the page doesn't lose it. */
  const keep = async () => {
    const now = latest.current
    if (!now.id || now.done || (now.subject === saved.current.subject && now.body === saved.current.body)) return
    await updateOutreach(now.id, { subject: now.subject, body: now.body })
    saved.current = { subject: now.subject, body: now.body }
  }

  useEffect(() => {
    if (started.current) return
    started.current = true
    write(false)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [contactId])
  useEffect(() => {
    const t = setTimeout(() => { keep().catch(() => {}) }, 2500)
    return () => clearTimeout(t)
  }, [subject, body])
  useEffect(() => {
    // Leaving the page cancels ordinary requests, so the last words go in one that outlives it.
    const leaving = () => {
      const now = latest.current
      if (now.id && !now.done && (now.subject !== saved.current.subject || now.body !== saved.current.body)) keepOnLeaving(now.id, now)
    }
    window.addEventListener("pagehide", leaving)
    return () => { window.removeEventListener("pagehide", leaving); keep().catch(() => {}) }
  }, [])
  const close = async () => {
    try {
      await keep()
      onClose()
    } catch (e) {
      setError(apiError(e, "Your changes weren't saved. Copy them before you close this."))
    }
  }

  if (busy) return <p className="text-xs text-text-faint">Writing a draft from your resume and the job post…</p>
  if (!draft) return (
    <div className="space-y-2">
      <p className="text-xs text-coral">{error}</p>
      <Button size="xs" variant="ghost" onClick={onClose}>Close</Button>
    </div>
  )

  const words = body.trim().split(/\s+/).filter(Boolean).length
  const openGmail = async () => {
    try {
      const r = await updateOutreach(draft.outreach_id, { subject, body, state: "opened" })
      window.open(r.gmail_url, "_blank", "noopener,noreferrer")
    } catch (e) {
      setError(apiError(e, "Couldn't save the draft."))
    }
  }
  const send = async () => {
    setSending(true)
    setError(null)
    try {
      const r = await sendOutreach(draft.outreach_id, { subject, body })
      setSent(`Sent to ${r.to} with ${r.attached}`)
      for (const k of ["today", "sent-emails", "followups"]) qc.invalidateQueries({ queryKey: [k] })
    } catch (e) {
      setError(apiError(e, "Couldn't tell whether it was sent. Look in Gmail's Sent folder before trying again."))
    } finally {
      setSending(false)
    }
  }
  const markSent = async () => {
    try {
      await updateOutreach(draft.outreach_id, { state: "sent" })
      setSent("Marked as sent")
      for (const k of ["today", "sent-emails", "followups"]) qc.invalidateQueries({ queryKey: [k] })
    } catch (e) {
      setError(apiError(e, "Couldn't update the draft."))
    }
  }

  return (
    <div className="space-y-3 rounded-lg border border-accent/25 bg-accent/[0.03] p-3">
      <div className="flex items-center justify-between gap-2">
        <span className="text-[11px] font-medium text-text-secondary">
          {draft.kind === "follow_up" ? "Follow-up" : "First email"} to {draft.to}
        </span>
        <span className="flex items-center gap-2">
          <Badge variant={draft.source === "ai" ? "accent" : "neutral"}>{{ ai: "AI draft", template: "Plain draft", kept: "Your saved draft" }[draft.source]}</Badge>
          {draft.source === "kept" && !sent && <button type="button" onClick={() => write(true)} className="text-[11px] text-accent-sub hover:underline">Write a new one</button>}
        </span>
      </div>
      {draft.warnings.map((w) => (
        <p key={w} className="flex gap-1.5 text-[11px] text-amber"><AlertTriangle className="h-3.5 w-3.5 shrink-0" aria-hidden />{w}</p>
      ))}
      <div>
        <label htmlFor={`subj-${contactId}`} className="mb-1 block text-[11px] font-medium text-text-secondary">Subject</label>
        <input id={`subj-${contactId}`} value={subject} onChange={(e) => setSubject(e.target.value)} className={fieldCls} />
      </div>
      <div>
        <label htmlFor={`body-${contactId}`} className="mb-1 block text-[11px] font-medium text-text-secondary">Message</label>
        <textarea id={`body-${contactId}`} value={body} onChange={(e) => setBody(e.target.value)} rows={9}
          className="w-full rounded-lg border border-border bg-white/[0.02] px-2.5 py-2 text-xs leading-relaxed text-text-primary outline-none focus:border-accent/60" />
        <p className={`mt-1 text-[11px] ${words > 150 ? "text-amber" : "text-text-faint"}`}>{words} words{words > 150 ? " · keep it under 150" : ""}</p>
      </div>
      {!sent && (
        <p className="text-[11px] text-text-muted">
          {draft.send_block
            ? <>{draft.send_block} {draft.send_block.includes("Settings") && <Link to="/settings" className="text-accent hover:underline">Open Settings</Link>}</>
            : "Goes from your Gmail with your resume attached. Nothing is sent until you press Send."}
        </p>
      )}
      {error && <p role="alert" className="text-[11px] text-coral">{error}</p>}
      {sent ? (
        <div className="space-y-2">
          <p role="status" className="flex items-center gap-1 text-xs text-green"><CheckCircle2 className="h-3.5 w-3.5" aria-hidden /> {sent}</p>
          <div className="flex flex-wrap gap-2">
            {!!draft.job_id && !applied.isSuccess && <Button size="sm" variant="secondary" disabled={applied.isPending} onClick={() => applied.mutate(draft.job_id!)}>I've applied for this job too</Button>}
            {applied.isSuccess && <Link to={`/applications/${applied.data.id}`} className="inline-flex h-8 items-center text-[12px] text-accent-sub hover:underline">On your board under Applied</Link>}
            <Link to="/opportunities?tab=drafts" className="inline-flex h-8 items-center px-1 text-[12px] text-accent-sub hover:underline">See what you've sent</Link>
          </div>
        </div>
      ) : (
        <div className="flex flex-wrap gap-2">
          {!draft.send_block && (
            <Button size="sm" className="gap-1.5" loading={sending} disabled={!subject.trim() || !body.trim()} onClick={send}><Send className="h-3.5 w-3.5" /> Send</Button>
          )}
          <Button size="sm" variant={draft.send_block ? "primary" : "secondary"} className="gap-1.5" disabled={sending} onClick={openGmail}><ExternalLink className="h-3.5 w-3.5" /> Open in Gmail</Button>
          {draft.send_block && <Button size="sm" variant="secondary" onClick={markSent}>I sent it</Button>}
          <Button size="sm" variant="ghost" disabled={sending} onClick={close}>Close</Button>
        </div>
      )}
    </div>
  )
}

/** Opens the profile (or a search for the name) and copies a note to paste. The person connects themselves. */
function LinkedInRow({ link, name }: { link: LinkedInLink; name: string }) {
  const [copied, setCopied] = useState(false)
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(link.note)
      setCopied(true)
      setTimeout(() => setCopied(false), 2500)
    } catch { /* clipboard blocked: the note is in the tooltip */ }
  }
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-1 text-[11px]">
      <a href={link.url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-accent hover:underline">
        {link.is_profile ? "LinkedIn profile" : `Find ${name.split(" ")[0]} on LinkedIn`} <ExternalLink className="h-3 w-3" aria-hidden />
      </a>
      <button type="button" onClick={copy} title={link.note} className="inline-flex items-center gap-1 text-text-secondary hover:text-text-primary">
        <Copy className="h-3 w-3" aria-hidden /> <span role="status">{copied ? "Copied" : "Copy connection note"}</span>
      </button>
    </div>
  )
}

function ContactBlock({ c, primary }: { c: FoundContact; primary?: boolean }) {
  const [drafting, setDrafting] = useState(false)
  const [reported, setReported] = useState<string | null>(null)
  const canDraft = !!c.id && !!c.email?.draft_allowed && !reported

  const report = async (what: "person" | "address") => {
    if (!c.id) return
    try {
      await reportContact(c.id, what)
      setReported(what === "person" ? "Thanks. This person won't be suggested for drafts." : "Thanks. This address is now marked as not working.")
    } catch (e) {
      setReported(apiError(e, "Couldn't send the report."))
    }
  }

  return (
    <div className={`space-y-2.5 ${primary ? "" : "rounded-lg border border-border p-3"}`}>
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="flex items-start gap-2.5">
          <div className="mt-0.5 flex h-8 w-8 items-center justify-center rounded-full bg-accent/10 text-accent">
            <UserRound className="h-4 w-4" aria-hidden />
          </div>
          <div>
            <p className="text-sm font-medium text-text-primary">{c.name}</p>
            <p className="text-xs text-text-muted">{c.role || "Role not listed"}</p>
          </div>
        </div>
        <Badge variant={c.score >= 80 ? "green" : "blue"}>Match {c.score}</Badge>
      </div>
      {c.reasons.length > 0 && <p className="text-[11px] text-text-faint">Why: {c.reasons.join(" · ")}</p>}
      {c.evidence.length > 0 && (
        <ul className="space-y-1">
          {c.evidence.map((e, i) => (
            <li key={i} className="text-[11px] text-text-muted">
              {e.claim}{" "}
              {e.source_url.startsWith("http") ? (
                <a href={e.source_url} target="_blank" rel="noopener noreferrer" className="text-accent hover:underline">{hostOf(e.source_url)}</a>
              ) : <span className="text-text-faint">({e.source_url})</span>}
            </li>
          ))}
        </ul>
      )}
      {c.email ? <EmailRow email={c.email} /> : c.email_note && (
        <p className="rounded-lg border border-border bg-white/[0.02] px-3 py-2 text-[11px] text-text-muted">{c.email_note}</p>
      )}
      {c.linkedin && <LinkedInRow link={c.linkedin} name={c.name} />}
      {reported && <p className="text-[11px] text-text-muted">{reported}</p>}
      {drafting && c.id ? <DraftPanel contactId={c.id} onClose={() => setDrafting(false)} /> : (
        <div className="flex flex-wrap gap-2">
          {canDraft && <Button size="sm" className="gap-1.5" onClick={() => setDrafting(true)}><Mail className="h-3.5 w-3.5" /> Write email</Button>}
          {c.id && !reported && (
            <>
              <Button size="xs" variant="ghost" className="gap-1" onClick={() => report("person")}><Flag className="h-3 w-3" /> Wrong person</Button>
              {c.email && <Button size="xs" variant="ghost" className="gap-1" onClick={() => report("address")}><Flag className="h-3 w-3" /> Wrong address</Button>}
            </>
          )}
        </div>
      )}
    </div>
  )
}

export function ResultView({ r }: { r: ContactResult }) {
  const inbox = r.fallback?.inbox
  return (
    <div className="space-y-4">
      {r.contact ? <ContactBlock c={r.contact} primary /> : (
        <p className="text-xs text-text-secondary">{!r.domain ? "Applyr couldn't work out this company's website, so it found nobody yet." : !r.pages_read?.length ? `Applyr couldn't open ${r.domain}, so it found nobody yet. Try again later.` : <>No one named on the job post or {r.domain || "the company's site"} clearly hires for this role.</>}</p>
      )}
      {r.fallback && (inbox || r.fallback.careers_url) && (
        <div className="space-y-2 rounded-lg border border-border bg-white/[0.02] p-3">
          <p className="text-[11px] font-medium text-text-secondary">{r.contact ? "Also available" : "Best way in"}</p>
          {inbox && <ContactBlock c={{ id: inbox.contact_id, name: "Hiring inbox", role: `${r.job.company || r.domain} recruiting`, score: 0, reasons: [], evidence: [], email: inbox }} primary />}
          {r.fallback.careers_url && (
            <a href={r.fallback.careers_url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-xs text-accent hover:underline">
              Careers page <ExternalLink className="h-3 w-3" />
            </a>
          )}
        </div>
      )}
      {r.alternates.length > 0 && (
        <details className="group">
          <summary className="cursor-pointer text-[11px] font-medium text-text-secondary">Other likely contacts ({r.alternates.length})</summary>
          <div className="mt-2 space-y-2">{r.alternates.map((c) => <ContactBlock key={c.id ?? c.name} c={c} />)}</div>
        </details>
      )}
      {!!r.linkedin_people?.length && (
        <div className="space-y-2.5 rounded-lg border border-border p-3">
          <p className="text-[11px] font-medium text-text-secondary">On LinkedIn, from a web search</p>
          {r.linkedin_people.map((p) => (
            <div key={p.url} className="space-y-1">
              <p className="text-xs text-text-primary">{p.name} <span className="text-text-muted">{p.headline}</span></p>
              <LinkedInRow link={{ url: p.url, is_profile: true, note: p.note }} name={p.name} />
            </div>
          ))}
          <p className="text-[11px] text-text-faint">Check they still work there before you connect.</p>
        </div>
      )}
      <p className="flex items-start gap-1.5 text-[11px] text-text-faint">
        <ShieldCheck className="h-3.5 w-3.5 shrink-0" aria-hidden />
        Read {r.pages_read.length} public page{r.pages_read.length === 1 ? "" : "s"} on {r.domain || "the company's site"}
        {r.format ? `; address format ${r.format.name}@ from ${r.format.source}` : ""}. Work emails only; nothing is sent without you.
      </p>
      {r.notes.map((n) => <p key={n} className="text-[11px] text-amber">{n}</p>)}
    </div>
  )
}

/** "Hiring contact" card for a saved job. */
export function JobContactCard({ jobId, company }: { jobId: number; company: string }) {
  const { search, start, starting, startError, running } = useContactSearch(jobId)
  const [domain, setDomain] = useState("")
  const r = search?.status === "done" ? search.result : null
  const needsDomain = !!r && !r.domain

  return (
    <div className="rounded-xl border border-border bg-bg-secondary p-5 space-y-4">
      <div className="flex items-center justify-between gap-2">
        <div className="text-[11px] font-medium uppercase tracking-wider text-text-muted flex items-center gap-2">
          <UserRound className="h-3.5 w-3.5 text-accent" /> Hiring contact
        </div>
        {r && !running && (
          <Button size="xs" variant="ghost" className="gap-1" onClick={() => start({ job_id: jobId, domain: domain || undefined })}>
            <RefreshCw className="h-3 w-3" /> Search again
          </Button>
        )}
      </div>

      {!search && !running && (
        <div className="space-y-2">
          <p className="text-xs text-text-muted">
            Find who's likely hiring for this role at {company}, with a work email checked against the company's own mail server.
          </p>
          <Button size="sm" className="gap-1.5" onClick={() => start({ job_id: jobId })}><Search className="h-3.5 w-3.5" /> Find hiring contact</Button>
        </div>
      )}
      {running && (
        <p className="flex items-center gap-2 text-xs text-text-muted" role="status">
          <span className="h-2 w-2 animate-pulse rounded-full bg-accent" />{search?.progress || "Starting"}… (usually under a minute)
        </p>
      )}
      {search?.status === "failed" && <p className="text-xs text-coral">{search.error}</p>}
      {startError && <p className="text-xs text-coral">{startError}</p>}
      {r && !running && <ResultView r={r} />}
      {needsDomain && !running && (
        <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); if (domain.trim()) start({ job_id: jobId, domain: domain.trim() }) }}>
          <label htmlFor={`domain-${jobId}`} className="sr-only">Company website</label>
          <input id={`domain-${jobId}`} value={domain} onChange={(e) => setDomain(e.target.value)} placeholder="Company website, e.g. acme.com" className={fieldCls} />
          <Button size="sm" type="submit" disabled={!domain.trim() || starting}>Search</Button>
        </form>
      )}
    </div>
  )
}

/** Search from any job link or pasted job text (Networking page). */
export function ContactFinderPanel() {
  const { search, start, starting, startError, running } = useContactSearch()
  const [mode, setMode] = useState<"link" | "text">("link")
  const [url, setUrl] = useState("")
  const [text, setText] = useState("")
  const [company, setCompany] = useState("")
  const [domain, setDomain] = useState("")
  const r = search?.status === "done" ? search.result : null

  const submit = (e: React.FormEvent) => {
    e.preventDefault()
    const extra = { company: company.trim() || undefined, domain: domain.trim() || undefined }
    start(mode === "link" ? { url: url.trim(), ...extra } : { text, ...extra })
  }
  const ready = mode === "link" ? !!url.trim() : text.trim().length > 40 && (!!company.trim() || !!domain.trim())

  return (
    <div className="rounded-xl border border-border bg-bg-secondary p-5 space-y-4">
      <div>
        <h2 className="text-sm font-semibold text-text-primary">Find the hiring contact for a job</h2>
        <p className="mt-1 text-xs text-text-muted">Paste a Greenhouse, Lever or Ashby link, or the job text. Applyr reads the job and the company's own site, then checks the address with the company's mail server.</p>
      </div>
      <form onSubmit={submit} className="space-y-3">
        <div className="flex gap-1" role="tablist" aria-label="Job input">
          {(["link", "text"] as const).map((m) => (
            <button key={m} type="button" role="tab" aria-selected={mode === m} onClick={() => setMode(m)}
              className={`rounded-md px-3 py-1.5 text-[11px] font-medium ${mode === m ? "bg-accent/10 text-accent" : "text-text-muted hover:text-text-secondary"}`}>
              {m === "link" ? "Job link" : "Paste job text"}
            </button>
          ))}
        </div>
        {mode === "link" ? (
          <div>
            <label htmlFor="cf-url" className="mb-1 block text-[11px] font-medium text-text-secondary">Job link</label>
            <input id="cf-url" type="url" value={url} onChange={(e) => setUrl(e.target.value)} placeholder="https://jobs.lever.co/acme/…" className={fieldCls} />
          </div>
        ) : (
          <div>
            <label htmlFor="cf-text" className="mb-1 block text-[11px] font-medium text-text-secondary">Job text</label>
            <textarea id="cf-text" value={text} onChange={(e) => setText(e.target.value)} rows={5}
              className="w-full rounded-lg border border-border bg-white/[0.02] px-2.5 py-2 text-xs text-text-primary outline-none focus:border-accent/60" />
          </div>
        )}
        <div className="grid gap-3 sm:grid-cols-2">
          <div>
            <label htmlFor="cf-company" className="mb-1 block text-[11px] font-medium text-text-secondary">Company {mode === "link" && <span className="text-text-faint">(optional)</span>}</label>
            <input id="cf-company" value={company} onChange={(e) => setCompany(e.target.value)} className={fieldCls} />
          </div>
          <div>
            <label htmlFor="cf-domain" className="mb-1 block text-[11px] font-medium text-text-secondary">Company website <span className="text-text-faint">(optional)</span></label>
            <input id="cf-domain" value={domain} onChange={(e) => setDomain(e.target.value)} placeholder="acme.com" className={fieldCls} />
          </div>
        </div>
        <Button type="submit" size="sm" className="gap-1.5" disabled={!ready || running} loading={starting}>
          <Search className="h-3.5 w-3.5" /> Find contact
        </Button>
      </form>
      {running && (
        <p className="flex items-center gap-2 text-xs text-text-muted" role="status">
          <span className="h-2 w-2 animate-pulse rounded-full bg-accent" />{search?.progress || "Starting"}…
        </p>
      )}
      {startError && <p className="text-xs text-coral">{startError}</p>}
      {search?.status === "failed" && <p className="text-xs text-coral">{search.error}</p>}
      {r && !running && (
        <div className="border-t border-border pt-4 space-y-2">
          <p className="text-xs text-text-secondary">{r.job.title || "Job"} · {r.job.company || r.domain}</p>
          <ResultView r={r} />
        </div>
      )}
    </div>
  )
}

/** Saved jobs whose hiring contact a run has already found (Contacts page). */
export function ContactQueue() {
  const { data } = useQuery({ queryKey: ["contactQueue"], queryFn: fetchContactQueue })
  if (!data) return null
  return (
    <section aria-label="Ready to contact" className="space-y-3">
      <div>
        <h2 className="text-base font-semibold tracking-tight text-text-primary">Ready to contact</h2>
        <p className="text-xs text-text-muted">
          {data.length ? "The hiring contact for your best jobs. You choose who to write to." : "After each run, the hiring contacts for your best jobs appear here."}
        </p>
      </div>
      {data.map((q, i) => <QueueRow key={q.id} q={q} open={i === 0} />)}
    </section>
  )
}

function QueueRow({ q, open }: { q: QueuedContact; open: boolean }) {
  const r = q.result
  if (!r) return null
  const who = r.contact?.name ?? (r.fallback?.inbox ? "Hiring inbox" : `${r.linkedin_people?.length ?? 0} on LinkedIn`)
  return (
    <details open={open} className="rounded-xl border border-border bg-bg-secondary">
      <summary className="flex cursor-pointer flex-wrap items-center justify-between gap-2 px-5 py-3.5">
        <span className="min-w-0">
          <span className="block truncate text-sm font-medium text-text-primary">{q.saved_job.title}</span>
          <span className="block truncate text-xs text-text-muted">{q.saved_job.company} · {who}</span>
        </span>
        {q.saved_job.fit_score != null && <Badge variant={q.saved_job.fit_score >= 80 ? "green" : "blue"}>Fit {q.saved_job.fit_score}</Badge>}
      </summary>
      <div className="space-y-4 border-t border-border px-5 py-4">
        <Link to={`/jobs/${q.saved_job.id}`} className="text-xs text-accent hover:underline">See the job</Link>
        <ResultView r={r} />
      </div>
    </details>
  )
}
