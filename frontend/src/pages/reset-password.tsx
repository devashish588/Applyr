import { useState } from "react"
import { Link } from "react-router-dom"
import { useMutation, useQuery } from "@tanstack/react-query"
import { fetchVouched, setNewPassword } from "@/api/account"
import { PlainPage } from "@/components/layout/plain-page"
import { Button } from "@/components/ui/button"
import { errorReason } from "@/lib/utils"

/** Opened from a link, whose secret is after the #, or after Google confirmed the address. */
export default function ResetPasswordPage() {
  const [token] = useState(() => window.location.hash.slice(1))
  const [password, setPassword] = useState("")
  const [show, setShow] = useState(false)
  const vouched = useQuery({ queryKey: ["vouched"], queryFn: fetchVouched, enabled: !token, retry: false })
  const save = useMutation({ mutationFn: () => setNewPassword(password, token), onSuccess: () => window.location.assign("/") })
  const may = !!token || vouched.data
  return (
    <PlainPage>
      <h1 className="text-[24px] font-semibold leading-tight tracking-tight">Choose a new password</h1>
      {!may ? (
        <div className="space-y-3 text-[14px]">
          <p role="status">{vouched.isLoading ? "One moment…" : vouched.isError ? "Applyr can't be reached. Reload the page to try again." : "This page needs a link, or a check with Google that is less than 15 minutes old."}</p>
          {!vouched.isLoading && <Link to="/forgot-password" className="text-accent-sub hover:underline">Start again</Link>}
        </div>
      ) : (
        <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); save.mutate() }}>
          <label htmlFor="new-password" className="block text-[13px] font-medium">New password</label>
          <input id="new-password" type={show ? "text" : "password"} required minLength={8} autoComplete="new-password" value={password} onChange={(e) => setPassword(e.target.value)}
            className="h-11 w-full rounded-lg border border-border bg-white/[0.02] px-3 text-[14px] outline-none focus:border-accent/60" />
          <label className="flex min-h-[32px] items-center gap-2 text-[13px] text-text-secondary"><input type="checkbox" checked={show} onChange={(e) => setShow(e.target.checked)} /> Show it</label>
          <p className="text-[13px] text-text-secondary">At least 8 characters. Other devices will be signed out.</p>
          {save.isError && <p role="alert" className="text-[13px] text-coral">{errorReason(save.error)} <Link to="/forgot-password" className="underline">Start again</Link></p>}
          <Button type="submit" className="h-11 w-full" disabled={save.isPending || save.isSuccess}>{save.isPending ? "Saving…" : "Save and sign in"}</Button>
        </form>
      )}
    </PlainPage>
  )
}
