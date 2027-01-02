import { useState } from "react"
import { Link } from "react-router-dom"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { CheckCircle2, ClipboardPaste, XCircle } from "lucide-react"
import { Button, Modal } from "@/components/ui"
import { pastePost, type PastePostResult } from "@/api/posts"

const fieldCls =
  "w-full rounded-lg border border-border bg-white/[0.02] px-2.5 py-2 text-xs text-text-primary outline-none focus:border-accent/60"

/** "Paste a post": India hiring posts and walk-ins, checked for fee scams and a real company (PRD R10). */
export function PastePostButton() {
  const [open, setOpen] = useState(false)
  const [text, setText] = useState("")
  const [link, setLink] = useState("")
  const [result, setResult] = useState<PastePostResult | null>(null)
  const qc = useQueryClient()
  const check = useMutation({
    mutationFn: () => pastePost(text, link),
    onSuccess: (r) => {
      setResult(r)
      if (r.listed) {
        qc.invalidateQueries({ queryKey: ["jobs"] })
        qc.invalidateQueries({ queryKey: ["today"] })
      }
    },
  })
  const close = () => { setOpen(false); setResult(null); check.reset() }
  const again = () => { setText(""); setLink(""); setResult(null); check.reset() }
  const err = check.error as { response?: { data?: { error?: string } } } | null

  return (
    <>
      <Button size="sm" variant="ghost" onClick={() => setOpen(true)}>
        <ClipboardPaste className="h-3.5 w-3.5" /> Paste a post
      </Button>
      <Modal open={open} onClose={close} title="Paste a hiring post or walk-in" size="md">
        {result ? (
          <div className="space-y-3">
            <div className="flex items-start gap-2">
              {result.listed
                ? <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-emerald-400" aria-hidden />
                : <XCircle className="mt-0.5 h-4 w-4 shrink-0 text-rose-400" aria-hidden />}
              <div>
                <p className="text-[13px] font-medium">
                  {result.listed ? "Added to your jobs. Only you can see it." : "Not added"}
                </p>
                <ul className="mt-1 space-y-0.5 text-[12px] text-text-muted">
                  {result.reasons.map((r) => <li key={r}>{r}</li>)}
                </ul>
              </div>
            </div>
            <dl className="grid grid-cols-[88px_1fr] gap-x-3 gap-y-1 rounded-lg border border-border p-3 text-[12px]">
              <dt className="text-text-faint">Type</dt><dd>{result.post.kind === "walk_in" ? "Walk-in" : "Hiring post"}</dd>
              <dt className="text-text-faint">Company</dt><dd>{result.post.company || "Not found"}</dd>
              <dt className="text-text-faint">Role</dt><dd>{result.post.role || "Not found"}</dd>
              {result.post.kind === "walk_in" && (<>
                <dt className="text-text-faint">Venue</dt><dd>{result.post.venue || "Not found"}</dd>
                <dt className="text-text-faint">Dates</dt><dd>{result.post.dates.join(", ") || "Not found"}</dd>
              </>)}
            </dl>
            <div className="flex justify-end gap-2">
              {result.listed && result.job_id
                ? <Link to={`/jobs/${result.job_id}`} onClick={close}><Button size="sm">Open the job</Button></Link>
                : null}
              <Button size="sm" variant="ghost" onClick={again}>Paste another</Button>
            </div>
          </div>
        ) : (
          <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); check.mutate() }}>
            <p className="text-[12px] text-text-muted">
              Paste a post from LinkedIn, WhatsApp, Telegram or a newspaper. Applyr lists it only if it asks for no money,
              names a company it can find online, and, for a walk-in, gives the venue and the date.
            </p>
            <div>
              <label htmlFor="pp-text" className="mb-1 block text-[11px] font-medium text-text-secondary">Post text</label>
              <textarea id="pp-text" value={text} onChange={(e) => setText(e.target.value)} rows={8} className={fieldCls} required minLength={30} />
            </div>
            <div>
              <label htmlFor="pp-link" className="mb-1 block text-[11px] font-medium text-text-secondary">
                Company website or job link <span className="text-text-faint">(optional)</span>
              </label>
              <input id="pp-link" value={link} onChange={(e) => setLink(e.target.value)} placeholder="acmesoft.in/careers" className={fieldCls} />
            </div>
            {err && <p className="text-[12px] text-rose-400" role="alert">{err.response?.data?.error || "Could not read the post."}</p>}
            <div className="flex justify-end">
              <Button size="sm" type="submit" disabled={check.isPending || text.trim().length < 30}>
                {check.isPending ? "Checking…" : "Check and add"}
              </Button>
            </div>
          </form>
        )}
      </Modal>
    </>
  )
}
