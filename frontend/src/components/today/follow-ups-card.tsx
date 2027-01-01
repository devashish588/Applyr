import { useState } from "react"
import { Link } from "react-router-dom"
import { Clock, MailCheck, MailWarning, RefreshCw, Reply, ShieldCheck } from "lucide-react"
import { useFollowUps, useSyncFollowUps } from "@/hooks/use-followups"
import { fetchGmailAuthUrl } from "@/api/settings"
import { cn } from "@/lib/utils"
import type { FollowUpItem } from "@/api/followups"

function when(iso?: string | null) {
  if (!iso) return ""
  const d = new Date(iso)
  const days = Math.floor((Date.now() - d.getTime()) / 86_400_000)
  return days <= 0 ? "today" : days === 1 ? "yesterday" : `${days} days ago`
}

function who(o: FollowUpItem) {
  const name = o.contact_name || o.to_email
  const at = o.job_company ? ` at ${o.job_company}` : ""
  return `${name}${at}`
}

/** Follow-ups and replies (PRD phase 3): filled from Gmail headers, never message bodies. */
export function FollowUpsCard() {
  const { data, isLoading, error } = useFollowUps()
  const sync = useSyncFollowUps()
  const [connecting, setConnecting] = useState(false)

  const allowReading = async () => {
    setConnecting(true)
    try {
      window.location.href = await fetchGmailAuthUrl()
    } catch {
      setConnecting(false)
    }
  }

  const empty = data && !data.replies.length && !data.follow_ups_due.length && !data.not_sent.length

  return (
    <section id="replies" className="mb-6 scroll-mt-4" aria-labelledby="followups-title">
      <div className="mb-2 flex items-end justify-between gap-3">
        <div>
          <h2 id="followups-title" className="text-[15px] font-medium tracking-tight text-text-primary">
            Follow-ups and replies
          </h2>
          {data?.can_read_replies && (
            <p className="mt-0.5 text-[12px] text-text-muted">
              {data.synced_at ? `Gmail checked ${when(data.synced_at)}` : "Gmail not checked yet"} · {data.tracked} emails tracked
            </p>
          )}
        </div>
        {data?.can_read_replies && (
          <button
            onClick={() => sync.mutate()}
            disabled={sync.isPending}
            className="flex items-center gap-1.5 rounded-lg border border-border bg-white/[0.02] px-3 py-1.5 text-[12px] font-medium text-text-primary transition hover:bg-white/[0.04] disabled:opacity-60"
          >
            <RefreshCw className={cn("h-3 w-3", sync.isPending && "animate-spin")} aria-hidden="true" />
            {sync.isPending ? "Checking Gmail…" : "Check Gmail now"}
          </button>
        )}
      </div>

      <div className="rounded-xl border border-border bg-surface p-5">
        {isLoading ? (
          <div className="h-16 animate-pulse rounded-lg bg-white/[0.02]" aria-busy="true" />
        ) : error ? (
          <p className="text-[13px] text-text-secondary">Could not load your follow-ups.</p>
        ) : data && data.gmail !== "connected" ? (
          <p className="text-[13px] text-text-secondary">
            Connect Gmail in <Link to="/settings" className="text-accent-sub hover:underline">Settings</Link> to
            track which emails you sent and who replied.
          </p>
        ) : data && !data.can_read_replies ? (
          <div className="flex items-start gap-3">
            <ShieldCheck className="mt-0.5 h-4 w-4 shrink-0 text-accent-sub" aria-hidden="true" />
            <div className="flex-1">
              <p className="text-[13px] text-text-primary">Let Applyr see who replied</p>
              <p className="mt-0.5 text-[12px] text-text-muted">
                Applyr would read only the sender, recipient, subject and date of your mail, never what it says,
                to mark emails as sent, replied or bounced. Google will ask you to approve this.
              </p>
              <button
                onClick={allowReading}
                disabled={connecting}
                className="mt-3 rounded-lg bg-accent/90 px-3.5 py-1.5 text-[12px] font-medium text-white transition hover:bg-accent disabled:opacity-60"
              >
                {connecting ? "Opening Google…" : "Allow reply tracking"}
              </button>
            </div>
          </div>
        ) : empty ? (
          <p className="text-[13px] text-text-muted">
            Nothing waiting. Emails you draft to contacts appear here once sent, with a nudge if nobody replies in 5 days.
          </p>
        ) : data ? (
          <div className="space-y-4">
            {sync.data?.sync && !sync.data.sync.ok && (
              <p role="alert" className="text-[12px] text-amber">Gmail could not be checked; reconnect Gmail in Settings.</p>
            )}
            <Group icon={Reply} tone="text-green" title="Replied" items={data.replies}
              line={(o) => `${who(o)} replied ${when(o.replied_at)}${o.reply_subject ? ` · "${o.reply_subject}"` : ""}`} />
            <Group icon={Clock} tone="text-amber" title="Follow up now" items={data.follow_ups_due}
              line={(o) => `${who(o)}: no reply in ${o.days_waiting} days`} />
            <Group icon={MailWarning} tone="text-text-muted" title="Drafted, not sent" items={data.not_sent}
              line={(o) => `${who(o)}, drafted ${when(o.created_at)}`} />
          </div>
        ) : null}
      </div>
    </section>
  )
}

function Group({ icon: Icon, tone, title, items, line }: {
  icon: React.ElementType; tone: string; title: string; items: FollowUpItem[]; line: (o: FollowUpItem) => string
}) {
  if (!items.length) return null
  return (
    <div>
      <div className={cn("mb-1.5 flex items-center gap-1.5 text-[12px] font-medium", tone)}>
        <Icon className="h-3.5 w-3.5" aria-hidden="true" /> {title} <span className="text-text-faint">({items.length})</span>
      </div>
      <ul className="space-y-1">
        {items.map((o) => (
          <li key={o.id} className="flex items-center justify-between gap-3 text-[12px]">
            <span className="truncate text-text-secondary">{line(o)}</span>
            {o.job_id ? (
              <Link to={`/jobs/${o.job_id}`} className="shrink-0 text-[11px] text-accent-sub hover:underline">
                {o.job_title || "Job"}
              </Link>
            ) : (
              <MailCheck className="h-3 w-3 shrink-0 text-text-faint" aria-hidden="true" />
            )}
          </li>
        ))}
      </ul>
    </div>
  )
}
