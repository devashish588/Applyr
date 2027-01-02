import { useEffect, useState } from "react"
import { saveJobResume, saveLetter } from "@/api/studio"
import { download } from "@/lib/download"
import { showError } from "@/store/toast-store"
import { Link, useNavigate, useParams } from "react-router-dom"
import { ArrowLeft, Check, Copy, Download, FileText, Mail, RefreshCw, Send, Sparkles, Pencil } from "lucide-react"
import { Topbar } from "@/components/layout/topbar"
import { Badge, Button, Spinner } from "@/components/ui"
import { LoadError } from "@/components/ui/load-error"
import { MatchScore } from "@/components/ui/match-score"
import { EvidenceList } from "@/components/ui/evidence-list"
import { fetchStudio, fetchStudioChat, fetchStudioVersions, generateStudio, restoreStudioVersion, sendStudioChatMessage } from "@/api/studio"
import { createApplication } from "@/api/applications"
import { errorReason, sanitizeCompany } from "@/lib/utils"

/** Prepare one application: the resume in order for this job, a cover letter to edit, and the next step. */
export default function StudioPage() {
  const { jobId } = useParams()
  const navigate = useNavigate()
  const [studio, setStudio] = useState<any>(null)
  const [loading, setLoading] = useState(true)
  const [error, setError] = useState<string | null>(null)
  const [note, setNote] = useState<string | null>(null)
  const [creating, setCreating] = useState(false)
  const [message, setMessage] = useState("")
  const [asking, setAsking] = useState(false)
  const [chatError, setChatError] = useState<string | null>(null)
  const [asked, setAsked] = useState<string[]>([])
  const [versions, setVersions] = useState<any[]>([])

  const load = async (generate = false) => {
    if (!jobId) return
    setLoading(true)
    setError(null)
    try {
      const build = () => generateStudio(Number(jobId))
      // Only "nothing saved yet" builds it: a failed load must not use up AI calls and replace the letter.
      setStudio(generate ? await build() : await fetchStudio(Number(jobId)).catch((e) => {
        if (e?.response?.status === 404) return build()
        throw e
      }))
      loadLetters()
    } catch (e: any) {
      setError(errorReason(e))
    } finally {
      setLoading(false)
    }
  }

  const loadLetters = () => {
    fetchStudioVersions(Number(jobId)).then((v) => setVersions(v || [])).catch(() => {})
    fetchStudioChat(Number(jobId)).then((m) => setAsked((m || []).filter((x: any) => x.role === "user" && !x.content.startsWith("[Edited by hand]")).map((x: any) => x.content))).catch(() => {})
  }

  const writeAgain = () => {
    if (resume.made_by === "you" && !window.confirm("Your own changes to the resume will be replaced. Carry on?")) return
    load(true)
  }
  useEffect(() => { load(false) }, [jobId]) // eslint-disable-line react-hooks/exhaustive-deps

  const ask = async () => {
    const text = message.trim()
    if (!text || asking) return
    setAsking(true)
    setChatError(null)
    try {
      const r = await sendStudioChatMessage(Number(jobId), text)
      setStudio((p: any) => ({ ...p, cover_letter: { status: r.status, text: r.cover_letter_text, doubts: r.doubts } }))
      setMessage("")
      loadLetters()
    } catch (e) {
      setChatError(`The letter wasn't changed. ${errorReason(e)}`)
    } finally {
      setAsking(false)
    }
  }

  const restore = async (id: number) => {
    try {
      const r = await restoreStudioVersion(Number(jobId), id)
      setStudio((p: any) => ({ ...p, cover_letter: { status: r.status ?? "READY", text: r.cover_letter_text, doubts: r.doubts } }))
      loadLetters()
    } catch (e) {
      setChatError(`Couldn't bring that one back. ${errorReason(e)}`)
    }
  }

  const putResume = async (text: string | null) => {
    const r = await saveJobResume(Number(jobId), text)
    setStudio((p: any) => ({ ...p, tailored_resume: r, tailoring_proposal: r }))
  }

  const save = async () => {
    setCreating(true)
    setNote(null)
    try {
      navigate(`/applications/${(await createApplication(Number(jobId))).id}`)
    } catch (e: any) {
      if (String(e?.response?.data?.error || "").includes("already exists")) navigate("/opportunities")
      else setNote(`Couldn't save it. ${errorReason(e)}`)
    } finally {
      setCreating(false)
    }
  }

  const top = <Topbar parent={{ to: "/discover", label: "Jobs" }} title="Prepare" icon={<FileText className="h-4 w-4 text-text-muted" />} />
  if (loading) return <>{top}<div className="grid flex-1 place-items-center p-8"><Spinner label="Getting your resume and letter ready. The first time can take up to a minute." /></div></>
  if (error || !studio) return (
    <>
      {top}
      <LoadError what="this application" onRetry={() => load(false)} />
      <p className="px-6 text-center text-[13px] text-text-secondary">{error}</p>
    </>
  )

  const job = studio.job || {}
  const letter = studio.cover_letter || {}
  const resume = studio.tailoring_proposal || studio.tailored_resume || {}
  const gaps: any[] = studio.skill_gaps || []
  const matched: string[] = studio.ats?.details?.matched_keywords || []
  const missing = gaps.filter((g) => g.gap_type === "UNSUPPORTED").map((g) => g.skill)
  const file = (kind: string) => `${[job.company, job.title, kind].filter(Boolean).join(" ").replace(/[^\w ]+/g, "").replace(/ +/g, "_")}`

  return (
    <>
      {top}
      <div className="w-full min-w-0 flex-1 overflow-y-auto p-4 sm:p-6">
        <div className="mx-auto max-w-4xl space-y-6">
          <Link to={`/jobs/${jobId}`} className="inline-flex items-center gap-1.5 text-[13px] text-text-secondary hover:text-text-primary"><ArrowLeft className="h-3.5 w-3.5" aria-hidden /> Back to the job</Link>

          <header className="flex flex-wrap items-start justify-between gap-4 rounded-xl border border-border bg-bg-secondary p-5">
            <div className="min-w-0">
              <h1 className="text-lg font-semibold tracking-tight">{job.title}</h1>
              <p className="text-[13px] text-text-secondary">{[sanitizeCompany(job.company), job.location].filter(Boolean).join(" · ")}</p>
              <div className="mt-3"><MatchScore score={job.fit_score ?? studio.match?.baseline?.final_score} label="Fit" showBar={false} size="sm" /></div>
            </div>
            <div className="flex flex-wrap gap-2">
              {job.url && <a href={job.url} target="_blank" rel="noreferrer"><Button size="sm" variant="secondary">Open the post</Button></a>}
              <Button size="sm" onClick={save} disabled={creating}>{creating ? "Saving…" : "Save to Applications"}</Button>
            </div>
            {note && <p role="alert" className="w-full text-[13px] text-coral">{note}</p>}
          </header>

          {(matched.length > 0 || missing.length > 0) && (
            <section className="space-y-3 rounded-xl border border-border bg-bg-secondary p-5">
              <h2 className="text-sm font-semibold">Your skills and this job</h2>
              <EvidenceList items={[...matched.map((s) => ({ label: s, status: "satisfied" as const })), ...missing.map((s) => ({ label: s, status: "missing" as const }))]} />
            </section>
          )}

          {studio.resume_changed && (
            <div role="status" className="flex flex-wrap items-center justify-between gap-3 rounded-xl border border-amber/20 bg-amber/[0.05] p-4 text-[13px]">
              <span>Your resume has changed since this was written.</span>
              <Button size="sm" variant="secondary" onClick={writeAgain}>Write again with the new one</Button>
            </div>
          )}

          <Document title="Cover letter" icon={<Mail className="h-4 w-4 text-accent" aria-hidden />} text={letter.text} file={file("cover letter")} url={`/api/applications/studio/${jobId}/letter`}
            onSave={async (text) => {
              const r = await saveLetter(Number(jobId), text)
              setStudio((p: any) => ({ ...p, cover_letter: { status: r.status, text: r.cover_letter_text } }))
              loadLetters()
            }}
            badge={letter.status === "READY" ? null : letter.status === "REQUIRES_REVIEW" ? "Check the facts" : "A start to edit"}
            hint={letter.status === "DRAFT" ? "A plain letter from your resume. Add a line on why this company before you send it." : letter.status === "REQUIRES_REVIEW" ? (letter.doubts?.length ? `Your resume doesn't back this up: ${letter.doubts.join(", ")}. Check it before you send the letter.` : "This version may say something your resume doesn't.") : undefined}>
            {letter.text && (
              <div className="space-y-2 border-t border-border pt-4">
                <label htmlFor="change" className="flex items-center gap-1.5 text-[13px] font-medium"><Sparkles className="h-3.5 w-3.5 text-accent" aria-hidden /> Ask AI to change it</label>
                <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); ask() }}>
                  <input id="change" value={message} onChange={(e) => setMessage(e.target.value)} disabled={asking} placeholder="Make the opening shorter"
                    className="h-9 min-w-0 flex-1 rounded-lg border border-border bg-white/[0.02] px-3 text-[13px] outline-none placeholder:text-text-faint focus:border-accent/60" />
                  <Button type="submit" size="sm" className="h-9" disabled={asking || !message.trim()} aria-label="Change the letter">{asking ? <Spinner size={14} /> : <Send className="h-3.5 w-3.5" aria-hidden />}</Button>
                </form>
                {asking && <p role="status" className="text-[12px] text-text-secondary">Rewriting the letter…</p>}
                {chatError && <p role="alert" className="text-[12px] text-coral">{chatError}</p>}
                {asked.length > 0 && <p className="text-[12px] text-text-secondary">Asked so far: {asked.slice(-3).join("; ")}</p>}
                {versions.length > 1 && (
                  <details className="text-[12px] text-text-secondary">
                    <summary className="cursor-pointer">Earlier letters ({versions.length - 1})</summary>
                    <ul className="mt-2 space-y-1.5">
                      {versions.slice(1).map((v) => (
                        <li key={v.id} className="flex items-center justify-between gap-3">
                          <span className="truncate">{new Date(v.created_at).toLocaleString()}: {v.preview}</span>
                          <button type="button" onClick={() => restore(v.id)} className="shrink-0 text-accent-sub hover:underline">Use this one</button>
                        </li>
                      ))}
                    </ul>
                  </details>
                )}
              </div>
            )}
          </Document>

          <Document title="Your resume for this job" icon={<FileText className="h-4 w-4 text-accent" aria-hidden />} text={resume.preview} file={file("resume")} url={`/api/applications/studio/${jobId}/resume`}
            onSave={putResume}
            hint={resume.made_by === "you" ? "Your own version for this job." : resume.made_by === "ai" ? "Put in order for this job by AI, using only what your resume says. Read it before you use it."
              : "Your own resume, with the skills this job asks for first."}
            empty={<p className="text-[13px] text-text-secondary">There's no resume to work from. <Link to="/resume" className="text-accent-sub hover:underline">Add yours</Link>, then press Write again.</p>}>
            {resume.made_by === "you" && <button type="button" onClick={() => putResume(null).catch((e) => showError(`Couldn't put it back. ${errorReason(e)}`))} className="self-start text-[13px] text-accent-sub hover:underline">Go back to the one Applyr wrote</button>}
            {resume.suggestions?.length > 0 && <p className="text-[13px] text-text-secondary">You have {resume.suggestions.join(", ")}, and this job asks for {resume.suggestions.length === 1 ? "it" : "them"}: show where you used {resume.suggestions.length === 1 ? "it" : "them"}.</p>}
          </Document>

          <div className="flex flex-wrap items-center justify-between gap-3 text-[13px] text-text-secondary">
            <span>Nothing is sent from here. Apply on the company's page, then mark it applied in Applications.</span>
            <Button size="sm" variant="secondary" onClick={writeAgain} className="gap-1.5"><RefreshCw className="h-3.5 w-3.5" aria-hidden /> Write again</Button>
          </div>
        </div>
      </div>
    </>
  )
}

function Document({ title, icon, text, file, url, onSave, badge, hint, empty, children }: {
  title: string; icon: React.ReactNode; text?: string | null; file: string; url: string; onSave: (text: string) => Promise<void>; badge?: string | null; hint?: string; empty?: React.ReactNode; children?: React.ReactNode
}) {
  const [copied, setCopied] = useState(false)
  const copy = async () => {
    try { await navigator.clipboard.writeText(text || ""); setCopied(true); setTimeout(() => setCopied(false), 2000) } catch { /* the text can still be selected by hand */ }
  }
  const [making, setMaking] = useState<string | null>(null)
  const get = async (kind: "pdf" | "docx") => {
    setMaking(kind)
    try { await download(`${url}.${kind}`, `${file}.${kind}`) } catch (e) { showError(`Couldn't make the file. ${errorReason(e)}`) } finally { setMaking(null) }
  }
  const [draft, setDraft] = useState<string | null>(null)
  const [saving, setSaving] = useState(false)
  const [problem, setProblem] = useState<string | null>(null)
  const keep = async () => {
    setSaving(true)
    setProblem(null)
    try { await onSave(draft!); setDraft(null) } catch (e) { setProblem(`Not saved. ${errorReason(e)}`) } finally { setSaving(false) }
  }
  const changed = draft !== null && draft !== text
  useEffect(() => {
    if (!changed) return
    const ask = (e: BeforeUnloadEvent) => e.preventDefault()
    window.addEventListener("beforeunload", ask)
    return () => window.removeEventListener("beforeunload", ask)
  }, [changed])
  return (
    <section className="space-y-4 rounded-xl border border-border bg-bg-secondary p-5">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <h2 className="flex items-center gap-2 text-sm font-semibold">{icon} {title} {badge && <Badge variant="amber">{badge}</Badge>}</h2>
        {text && draft === null && (
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="secondary" onClick={() => setDraft(text)}><Pencil className="h-3 w-3" aria-hidden />Edit</Button>
            <Button size="sm" variant="secondary" onClick={copy}>{copied ? <Check className="h-3 w-3" aria-hidden /> : <Copy className="h-3 w-3" aria-hidden />}{copied ? "Copied" : "Copy"}</Button>
            <Button size="sm" variant="secondary" disabled={!!making} onClick={() => get("pdf")}><Download className="h-3 w-3" aria-hidden />{making === "pdf" ? "Making…" : "PDF"}</Button>
            <Button size="sm" variant="secondary" disabled={!!making} onClick={() => get("docx")}><Download className="h-3 w-3" aria-hidden />{making === "docx" ? "Making…" : "Word"}</Button>
          </div>
        )}
      </div>
      {hint && text && <p className="text-[13px] text-text-secondary">{hint}</p>}
      {draft !== null ? (
        <div className="space-y-3">
          <textarea aria-label={title} value={draft} onChange={(e) => setDraft(e.target.value)} rows={18} autoFocus
            className="w-full rounded-lg border border-border bg-black/20 p-4 text-[13px] leading-relaxed outline-none focus:border-accent/60" />
          {problem && <p role="alert" className="text-[13px] text-coral">{problem}</p>}
          <div className="flex gap-2"><Button size="sm" disabled={saving || !changed || !draft.trim()} onClick={keep}>{saving ? "Saving…" : "Save"}</Button>
            <Button size="sm" variant="ghost" disabled={saving} onClick={() => { setDraft(null); setProblem(null) }}>Don't change it</Button></div>
        </div>
      ) : text ? <div tabIndex={0} className="max-h-[420px] overflow-auto whitespace-pre-wrap break-words rounded-lg border border-border bg-black/20 p-4 text-[13px] leading-relaxed">{text}</div>
        : empty ?? <p className="text-[13px] text-text-secondary">Nothing written yet. Press Write again below.</p>}
      {children}
    </section>
  )
}
