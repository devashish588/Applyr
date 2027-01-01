import { useState } from "react"
import { Link } from "react-router-dom"
import { useMutation } from "@tanstack/react-query"
import { MessageSquare, Send } from "lucide-react"
import { askCopilot } from "@/api/copilot"
import { FormattedText } from "@/components/ui/formatted-text"
import { AiSourceNote } from "@/components/ui/ai-source-note"
import { cn } from "@/lib/utils"

interface Turn {
  role: "user" | "assistant"; content: string; offline?: boolean
  grounding?: "job_post" | "general"; unsourced?: string[]
}

const STARTERS = [
  "Does this job fit my resume? What's missing?",
  "What should I highlight when I apply?",
  "What will they likely ask in the interview?",
]

/** "Ask about this job" (PRD module review): Career Copilot, answering from this posting. */
export function AskAboutJob({ jobId }: { jobId: number }) {
  const [turns, setTurns] = useState<Turn[]>([])
  const [draft, setDraft] = useState("")
  const ask = useMutation({
    mutationFn: (message: string) =>
      askCopilot({ message, job_id: jobId, history: turns.map(({ role, content }) => ({ role, content })) }),
    onSuccess: (res) => setTurns((t) => [...t, { role: "assistant", content: res.message, offline: res.offline, grounding: res.grounding, unsourced: res.unsourced }]),
  })

  const send = (text: string) => {
    const message = text.trim()
    if (!message || ask.isPending) return
    setTurns((t) => [...t, { role: "user", content: message }])
    setDraft("")
    ask.mutate(message)
  }

  return (
    <section aria-labelledby="ask-job-title" className="rounded-xl border border-border bg-surface p-5">
      <h2 id="ask-job-title" className="flex items-center gap-2 text-[13px] font-medium text-text-primary">
        <MessageSquare className="h-4 w-4 text-accent-sub" aria-hidden="true" /> Ask about this job
      </h2>
      <p className="mt-0.5 text-[12px] text-text-muted">Answers come from this posting and your active resume.</p>

      {turns.length > 0 && (
        <ol className="mt-4 space-y-3" aria-live="polite">
          {turns.map((t, i) => (
            <li key={i} className={cn("rounded-lg px-3 py-2 text-[13px]", t.role === "user" ? "ml-8 bg-accent/[0.08] text-text-primary" : "mr-8 bg-white/[0.02] text-text-secondary")}>
              {t.offline && (
                <p className="mb-1.5 text-[11px] text-amber">
                  The AI couldn't be reached, so this is a general tip, not an answer about this job. Add a working AI key in{" "}
                  <Link to="/settings" className="underline">Settings</Link>.
                </p>
              )}
              {t.role === "assistant" ? <FormattedText content={t.content} /> : t.content}
              {t.role === "assistant" && t.grounding && !t.offline && (
                <AiSourceNote grounding={t.grounding} unsourced={t.unsourced} className="mt-1.5" />
              )}
            </li>
          ))}
          {ask.isPending && <li className="mr-8 animate-pulse rounded-lg bg-white/[0.02] px-3 py-2 text-[13px] text-text-faint">Reading the posting…</li>}
        </ol>
      )}
      {ask.isError && (
        <p role="alert" className="mt-3 text-[12px] text-amber">Couldn't get an answer. Check the backend is running and try again.</p>
      )}

      {turns.length === 0 && (
        <div className="mt-3 flex flex-wrap gap-1.5">
          {STARTERS.map((q) => (
            <button key={q} onClick={() => send(q)}
              className="min-h-[32px] rounded-full border border-border px-3 text-[12px] text-text-secondary transition hover:border-accent/40 hover:text-text-primary">
              {q}
            </button>
          ))}
        </div>
      )}

      <form onSubmit={(e) => { e.preventDefault(); send(draft) }} className="mt-3 flex gap-2">
        <label htmlFor="ask-job-input" className="sr-only">Your question about this job</label>
        <input
          id="ask-job-input"
          value={draft}
          onChange={(e) => setDraft(e.target.value)}
          placeholder="Ask anything about this role…"
          className="h-10 min-w-0 flex-1 rounded-lg border border-border bg-white/[0.02] px-3 text-[13px] text-text-primary outline-none placeholder:text-text-faint focus:border-accent/60"
        />
        <button type="submit" disabled={!draft.trim() || ask.isPending}
          className="inline-flex h-10 items-center gap-1.5 rounded-lg bg-accent/90 px-3.5 text-[13px] font-medium text-white transition hover:bg-accent disabled:opacity-50">
          <Send className="h-3.5 w-3.5" aria-hidden="true" /> Ask
        </button>
      </form>
    </section>
  )
}
