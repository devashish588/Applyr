import { useState } from "react"
import { Link } from "react-router-dom"
import { useMutation } from "@tanstack/react-query"
import { askForPassword } from "@/api/account"
import { loginUrl } from "@/api/auth"
import { PlainPage } from "@/components/layout/plain-page"
import { Button, buttonVariants } from "@/components/ui/button"
import { useAuth } from "@/hooks/use-auth"
import { errorReason } from "@/lib/utils"

/** A new password: at once with Google for a Gmail address, otherwise with a link. */
export default function ForgotPasswordPage() {
  const google = useAuth().data?.google ?? false
  const [email, setEmail] = useState("")
  const ask = useMutation({ mutationFn: () => askForPassword(email.trim()) })
  return (
    <PlainPage>
      <div className="space-y-2">
        <h1 className="text-[24px] font-semibold leading-tight tracking-tight">Set a new password</h1>
        <p className="text-[14px] text-text-secondary">Your jobs, letters and notes stay as they are.</p>
      </div>
      {google && (
        <section className="space-y-3">
          <h2 className="text-[15px] font-medium">Is it a Gmail address?</h2>
          <p className="text-[13px] text-text-secondary">Show it's yours by signing in to Google with it. Then you can choose a new password straight away.</p>
          <a href={`${loginUrl()}?reset=1`} className={buttonVariants({ variant: "primary", size: "lg", className: "h-11 w-full" })}>Continue with Google</a>
        </section>
      )}
      <section className="space-y-3">
        {google && <h2 className="text-[15px] font-medium">Another address</h2>}
        {ask.isSuccess ? (
          <p role="status" className="text-[14px]">
            {ask.data.how === "email" ? "If that address has an account with a password, a link is on its way. It works for 24 hours."
              : "Noted. If that address has an account with a password, whoever runs this Applyr can now send you a link. Applyr can't tell them for you, so let them know you asked."}
          </p>
        ) : (
          <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); ask.mutate() }}>
            <label htmlFor="forgot-email" className="block text-[13px] font-medium">Your email address</label>
            <input id="forgot-email" type="email" required autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)}
              className="h-11 w-full rounded-lg border border-border bg-white/[0.02] px-3 text-[14px] outline-none focus:border-accent/60" />
            {ask.isError && <p role="alert" className="text-[13px] text-coral">{errorReason(ask.error)}</p>}
            <Button type="submit" variant={google ? "secondary" : "primary"} className="h-11 w-full" disabled={ask.isPending}>{ask.isPending ? "Asking…" : "Ask for a link"}</Button>
          </form>
        )}
      </section>
      <Link to="/" className="text-[13px] text-accent-sub hover:underline">Back to sign in</Link>
    </PlainPage>
  )
}
