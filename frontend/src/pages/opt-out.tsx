import { useState } from "react"
import { useMutation } from "@tanstack/react-query"
import client from "@/api/client"
import { PlainPage } from "@/components/layout/plain-page"
import { Button } from "@/components/ui/button"
import { errorReason } from "@/lib/utils"

/** For people who got an email from someone using Applyr: no account needed. */
export default function OptOutPage() {
  const [email, setEmail] = useState("")
  const ask = useMutation({
    mutationFn: async () => (await client.post("/api/opt-outs", { email: email.trim() })).data as { message: string },
  })
  return (
    <PlainPage>
      <div className="space-y-3">
        <h1 className="text-balance text-[28px] font-semibold leading-tight tracking-tight">Stop emails from Applyr users</h1>
        <p className="text-[14px] text-text-secondary">
          Enter your work email address. Applyr will stop showing it to job seekers and stop drafting emails to it. We keep only a scrambled form of it, to recognise it.
        </p>
      </div>
      {ask.isSuccess ? <p role="status" className="text-[14px] text-text-primary">{ask.data.message}</p> : (
        <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); ask.mutate() }}>
          <label htmlFor="opt-email" className="block text-[13px] font-medium">Your email address</label>
          <input id="opt-email" type="email" required autoComplete="email" value={email} onChange={(e) => setEmail(e.target.value)}
            className="h-11 w-full rounded-lg border border-border bg-white/[0.02] px-3 text-[14px] outline-none focus:border-accent/60" />
          {ask.isError && <p role="alert" className="text-[13px] text-coral">{errorReason(ask.error)}</p>}
          <Button type="submit" className="h-11 w-full" disabled={ask.isPending}>{ask.isPending ? "Saving…" : "Leave me out"}</Button>
        </form>
      )}
    </PlainPage>
  )
}
