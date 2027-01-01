import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { CalendarClock } from "lucide-react"
import { changeScheduledAccount, fetchScheduledAccount, type ScheduledAction } from "@/api/scheduled-account"
import { Button } from "@/components/ui/button"
import { errorReason } from "@/lib/utils"

/** Whose settings the scheduled runs use. With one account there is nothing to say. */
export function ScheduledAccountCard() {
  const qc = useQueryClient()
  const { data: d } = useQuery({ queryKey: ["scheduled-account"], queryFn: fetchScheduledAccount, retry: false })
  const change = useMutation({
    mutationFn: (c: ScheduledAction) => changeScheduledAccount(c),
    onSuccess: (now) => qc.setQueryData(["scheduled-account"], now),
  })
  if (!d?.several) return null
  const button = (label: string, c: ScheduledAction, main = false) => (
    <Button size="sm" variant={main ? "primary" : "secondary"} disabled={change.isPending} onClick={() => change.mutate(c)}>{label}</Button>
  )

  return (
    <section aria-labelledby="scheduled-title" className={`mb-6 space-y-3 rounded-xl border p-5 ${d.mine ? "border-border bg-bg-secondary" : "border-amber/20 bg-amber/[0.05]"}`}>
      <h3 id="scheduled-title" className="flex items-center gap-2 text-sm font-semibold"><CalendarClock className="h-4 w-4 text-accent" aria-hidden /> Scheduled runs</h3>
      <p role="status" className="text-[13px] text-text-primary">
        {d.mine ? "Scheduled runs use this account: its resume, job preferences and AI keys."
          : <>Scheduled runs use another account{d.account ? <> (<span className="break-all">{d.account}</span>)</> : ""}, so the settings on this page don't change them. They do change runs you start with Run Discovery.</>}
      </p>
      {!d.mine && !d.owner && (
        <div className="flex flex-wrap items-center gap-3">
          {d.asked || d.chosen ? (
            <>
              <span className="text-[13px] text-text-secondary">{d.chosen ? "This account was chosen, but it has no resume. Add one and scheduled runs will use it." : "You asked for them to use this account. The owner can accept in their Settings."}</span>
              {button("Take it back", { action: "withdraw" })}
            </>
          ) : button("Ask the owner to use this account", { action: "ask" }, true)}
        </div>
      )}
      {d.mine && d.chosen && !d.owner && button("Stop using this account", { action: "withdraw" })}
      {d.owner && d.requests.filter((r) => r.email).map((r) => (
        <div key={r.id} className="flex flex-wrap items-center justify-between gap-3 border-t border-border pt-3">
          <span className="min-w-0 break-all text-[13px] text-text-secondary">{r.email} asked for scheduled runs to use their account{r.has_resume ? "" : ", but has no resume yet"}.</span>
          {r.has_resume && button("Use this account", { action: "choose", user_id: r.id }, true)}
        </div>
      ))}
      {d.owner && d.chosen && button("Go back to the oldest account", { action: "reset" })}
      {change.isError && <p role="alert" className="text-[13px] text-coral">{errorReason(change.error)}</p>}
    </section>
  )
}
