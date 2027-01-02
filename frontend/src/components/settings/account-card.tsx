import { useState } from "react"
import { Link } from "react-router-dom"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { UserRound } from "lucide-react"
import { changePassword, deleteAccount, fetchPasswordRequests, makePasswordLink } from "@/api/account"
import { fetchScheduledAccount } from "@/api/scheduled-account"
import { Button } from "@/components/ui/button"
import { useAuth } from "@/hooks/use-auth"
import { ago } from "@/lib/dates"
import { download } from "@/lib/download"
import { errorReason } from "@/lib/utils"
import { showDone, showError } from "@/store/toast-store"

const field = "h-10 w-full rounded-lg border border-border bg-white/[0.02] px-3 text-[13px] outline-none focus:border-accent/60"

/** Your account: password, a copy of everything, and deleting it. */
export function AccountCard() {
  const user = useAuth().data?.user
  const [open, setOpen] = useState<"password" | "delete" | null>(null)
  const take = useMutation({ mutationFn: () => download("/api/user/export?file=1", "applyr-my-data.zip"), meta: { failed: "download your data" } })
  if (!user) return null
  return (
    <section aria-labelledby="account-title" className="mb-6 space-y-4 rounded-xl border border-border bg-bg-secondary p-5">
      <div>
        <h3 id="account-title" className="flex items-center gap-2 text-sm font-semibold"><UserRound className="h-4 w-4 text-accent" aria-hidden /> Your account</h3>
        <p className="mt-1 break-all text-[13px] text-text-secondary">{user.email}{!user.has_password && " · signs in with Google"}</p>
      </div>
      <PasswordRequests />
      <div className="flex flex-wrap gap-2">
        {user.has_password && <Button variant="secondary" onClick={() => setOpen(open === "password" ? null : "password")} aria-expanded={open === "password"}>Change password</Button>}
        <Button variant="secondary" loading={take.isPending} onClick={() => take.mutate()}>Download my data</Button>
        <Button variant="ghost" onClick={() => setOpen(open === "delete" ? null : "delete")} aria-expanded={open === "delete"}>Delete my account</Button>
      </div>
      {open === "password" && <ChangePassword done={() => setOpen(null)} />}
      {open === "delete" && <DeleteAccount email={user.email} close={() => setOpen(null)} />}
      <p className="text-[13px]"><Link to="/privacy" className="text-accent-sub hover:underline">What Applyr keeps, and where it goes</Link></p>
    </section>
  )
}

function ChangePassword({ done }: { done: () => void }) {
  const [old, setOld] = useState("")
  const [next, setNext] = useState("")
  const save = useMutation({ mutationFn: () => changePassword(old, next), onSuccess: () => { showDone("Password changed. Your other devices are signed out."); done() } })
  return (
    <form className="max-w-sm space-y-3" onSubmit={(e) => { e.preventDefault(); save.mutate() }}>
      <div><label htmlFor="pw-old" className="mb-1 block text-[13px] text-text-secondary">Current password</label><input id="pw-old" type="password" required autoComplete="current-password" value={old} onChange={(e) => setOld(e.target.value)} className={field} /></div>
      <div><label htmlFor="pw-new" className="mb-1 block text-[13px] text-text-secondary">New password, at least 8 characters</label><input id="pw-new" type="password" required minLength={8} autoComplete="new-password" value={next} onChange={(e) => setNext(e.target.value)} className={field} /></div>
      {save.isError && <p role="alert" className="text-[13px] text-coral">Not changed. {errorReason(save.error)}</p>}
      <Button type="submit" disabled={save.isPending}>{save.isPending ? "Saving…" : "Save new password"}</Button>
    </form>
  )
}

function DeleteAccount({ email, close }: { email: string; close: () => void }) {
  const [typed, setTyped] = useState("")
  const { data: role } = useQuery({ queryKey: ["scheduled-account"], queryFn: fetchScheduledAccount, retry: false })
  const remove = useMutation({ mutationFn: () => deleteAccount(typed), onSuccess: () => window.location.assign("/") })
  return (
    <form className="space-y-3 rounded-lg border border-coral/30 p-4 text-[13px]" onSubmit={(e) => { e.preventDefault(); remove.mutate() }}>
      <p>This deletes your resume, applications, letters, notes, contacts and emails in Applyr, at once and for good. Emails already sent stay in Gmail. Download your data first if you may want it.</p>
      {role?.owner && role.several && <p className="text-amber">You run this Applyr. After this, the next oldest account does.</p>}
      <div className="max-w-sm"><label htmlFor="del-email" className="mb-1 block text-text-secondary">Type <span className="break-all font-medium text-text-primary">{email}</span> to confirm</label>
        <input id="del-email" autoComplete="off" value={typed} onChange={(e) => setTyped(e.target.value)} className={field} /></div>
      {remove.isError && <p role="alert" className="text-coral">Not deleted. {errorReason(remove.error)}</p>}
      <div className="flex flex-wrap gap-2">
        <Button type="submit" variant="danger" disabled={remove.isPending || typed.trim().toLowerCase() !== email.toLowerCase()}>{remove.isPending ? "Deleting…" : "Delete everything"}</Button>
        <Button type="button" variant="ghost" onClick={close}>Keep my account</Button>
      </div>
    </form>
  )
}

/** Only the owner gets any: people who forgot their password and need a link. */
function PasswordRequests() {
  const qc = useQueryClient()
  const { data } = useQuery({ queryKey: ["password-requests"], queryFn: fetchPasswordRequests, retry: false })
  const [made, setMade] = useState<{ email: string; link: string } | null>(null)
  const make = useMutation({ mutationFn: makePasswordLink, meta: { failed: "make that link" }, onSuccess: (m) => { setMade(m); qc.invalidateQueries({ queryKey: ["password-requests"] }) } })
  const copy = async () => { try { await navigator.clipboard.writeText(made!.link); showDone("Copied.") } catch { showError("Couldn't copy it. Select the link and copy it yourself.") } }
  if (!data?.length && !made) return null
  return (
    <div className="space-y-3 rounded-lg border border-amber/20 bg-amber/[0.05] p-4 text-[13px]">
      {(data ?? []).map((r) => (
        <div key={r.user_id} className="flex flex-wrap items-center justify-between gap-2">
          <span className="min-w-0 break-all">{r.email} forgot their password ({ago(r.asked_at)}).</span>
          <Button size="sm" variant="secondary" disabled={make.isPending} onClick={() => make.mutate(r.user_id)}>Make a link</Button>
        </div>
      ))}
      {made && (
        <div className="space-y-2">
          <p>Send this link to <span className="break-all font-medium">{made.email}</span> and nowhere else: whoever opens it gets into that account. It works once, for 24 hours.</p>
          <p className="break-all rounded-lg border border-border bg-bg p-2 font-mono text-[12px]">{made.link}</p>
          <div className="flex flex-wrap gap-2">
            <Button size="sm" variant="secondary" onClick={copy}>Copy link</Button>
            <a className="inline-flex h-8 items-center px-2 text-accent-sub hover:underline" target="_blank" rel="noreferrer"
              href={`https://mail.google.com/mail/?view=cm&fs=1&to=${encodeURIComponent(made.email)}&su=${encodeURIComponent("Your new Applyr password")}&body=${encodeURIComponent(`Set a new password here within 24 hours:\n${made.link}\n\nIf you didn't ask for this, ignore it.`)}`}>Write it in Gmail</a>
          </div>
        </div>
      )}
    </div>
  )
}
