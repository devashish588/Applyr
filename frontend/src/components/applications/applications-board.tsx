import { useState } from "react"
import { Link } from "react-router-dom"
import { Briefcase, ExternalLink, GraduationCap, Wand2 } from "lucide-react"
import { useBoard, useMoveApplication } from "@/hooks/use-applications"
import { Button, EmptyState, Modal } from "@/components/ui"
import { cn, sanitizeCompany } from "@/lib/utils"
import type { BoardCard, BoardColumn } from "@/api/applications"

const COLUMNS: { key: BoardColumn; label: string; dot: string }[] = [
  { key: "saved", label: "Saved", dot: "bg-blue/70" },
  { key: "applied", label: "Applied", dot: "bg-accent/70" },
  { key: "interview", label: "Interview", dot: "bg-amber/70" },
  { key: "offer", label: "Offer", dot: "bg-green/70" },
  { key: "closed", label: "Closed", dot: "bg-text-faint" },
]
const ORDER = COLUMNS.map((c) => c.key)

const STATE_NOTE: Record<string, string> = {
  DISCOVERED: "Saved",
  PREPARING: "Preparing",
  READY_TO_APPLY: "Ready to apply",
  SCREENING: "Screening",
  FINAL: "Final round",
}

const OUTCOMES: { value: string; label: string; offerOnly?: boolean }[] = [
  { value: "REJECTED", label: "They said no" },
  { value: "WITHDRAWN", label: "I withdrew" },
  { value: "EXPIRED", label: "Posting expired or no answer" },
  { value: "ACCEPTED", label: "I accepted the offer", offerOnly: true },
  { value: "DECLINED", label: "I declined the offer", offerOnly: true },
]
const OUTCOME_LABEL: Record<string, string> = {
  REJECTED: "Rejected", WITHDRAWN: "Withdrew", EXPIRED: "Expired", ACCEPTED: "Accepted", DECLINED: "Declined", UNKNOWN: "Closed",
}

/** Columns a card may move to: forward only, or Closed (same rules as the backend). */
function targets(from: BoardColumn): BoardColumn[] {
  if (from === "closed") return []
  return ORDER.filter((c) => c !== from && (c === "closed" || ORDER.indexOf(c) > ORDER.indexOf(from)))
}

function ago(iso?: string | null) {
  if (!iso) return ""
  const days = Math.floor((Date.now() - new Date(iso).getTime()) / 86_400_000)
  return days <= 0 ? "today" : days === 1 ? "yesterday" : `${days} days ago`
}

/** The Applications board (PRD phase 3): Saved, Applied, Interview, Offer, Closed. */
export function ApplicationsBoard() {
  const { data, isLoading, error } = useBoard()
  const move = useMoveApplication()
  const [dragging, setDragging] = useState<BoardCard | null>(null)
  const [over, setOver] = useState<BoardColumn | null>(null)
  const [closing, setClosing] = useState<BoardCard | null>(null)
  const [moveError, setMoveError] = useState<string | null>(null)

  const doMove = (card: BoardCard, column: BoardColumn, outcome?: string) => {
    if (!targets(card.column).includes(column)) return
    if (column === "closed" && !outcome) {
      setClosing(card)
      return
    }
    setMoveError(null)
    move.mutate(
      { appId: card.id, column, outcome },
      { onError: (e: any) => setMoveError(e?.response?.data?.error || "That move didn't work. Try again.") },
    )
  }

  if (isLoading) {
    return (
      <div className="flex gap-3 overflow-hidden p-4 sm:p-6" aria-busy="true">
        {COLUMNS.map((c) => <div key={c.key} className="h-64 min-w-[240px] flex-1 animate-pulse rounded-xl bg-white/[0.02]" />)}
      </div>
    )
  }
  if (error || !data) {
    return <EmptyState icon={Briefcase} title="Couldn't load your applications" description="Check that the backend is running, then reload." />
  }
  if (data.total === 0) {
    return (
      <EmptyState
        icon={Briefcase}
        title="No applications yet"
        description="Save a job from Today or Jobs, or open one in Prepare, and it appears here under Saved."
      />
    )
  }

  return (
    <div className="flex min-h-0 flex-1 flex-col">
      {moveError && (
        <p role="alert" className="mx-4 mt-3 rounded-lg border border-amber/30 bg-amber/[0.06] px-3 py-2 text-[12px] text-amber sm:mx-6">
          {moveError}
        </p>
      )}
      <div className="flex min-h-0 flex-1 snap-x scroll-px-4 gap-3 overflow-x-auto p-4 sm:snap-none sm:p-6 lg:gap-2.5">
        {COLUMNS.map((col) => {
          const cards = data.columns[col.key] || []
          const canDrop = !!dragging && targets(dragging.column).includes(col.key)
          return (
            <section
              key={col.key}
              aria-labelledby={`col-${col.key}`}
              onDragOver={(e) => { if (canDrop) { e.preventDefault(); setOver(col.key) } }}
              onDragLeave={() => setOver((c) => (c === col.key ? null : c))}
              onDrop={(e) => { e.preventDefault(); if (dragging) doMove(dragging, col.key); setDragging(null); setOver(null) }}
              className={cn(
                "flex w-[78vw] shrink-0 snap-start flex-col rounded-xl border transition-colors sm:w-auto sm:min-w-[200px] sm:flex-1 lg:min-w-[160px]",
                over === col.key && canDrop ? "border-accent/40 bg-accent/[0.03]" : "border-border bg-bg-secondary",
                dragging && !canDrop && dragging.column !== col.key && "opacity-50",
              )}
            >
              <header className="flex items-center gap-2 border-b border-border px-3.5 py-3">
                <span className={cn("h-1.5 w-1.5 rounded-full", col.dot)} aria-hidden="true" />
                <h2 id={`col-${col.key}`} className="text-[11px] font-medium uppercase tracking-wider text-text-muted">{col.label}</h2>
                <span className="ml-auto rounded-full bg-white/[0.04] px-2 py-0.5 text-[11px] tabular-nums text-text-faint">{cards.length}</span>
              </header>
              <ul className="flex flex-1 flex-col gap-2 overflow-y-auto p-2">
                {cards.length === 0 ? (
                  <li className="rounded-lg border border-dashed border-border py-8 text-center text-[11px] text-text-faint">
                    {canDrop ? "Drop here" : "Nothing here"}
                  </li>
                ) : cards.map((card) => (
                  <Card
                    key={card.id}
                    card={card}
                    busy={move.isPending && move.variables?.appId === card.id}
                    isDragging={dragging?.id === card.id}
                    onDragStart={() => setDragging(card)}
                    onDragEnd={() => { setDragging(null); setOver(null) }}
                    onMove={(to) => doMove(card, to)}
                  />
                ))}
              </ul>
            </section>
          )
        })}
      </div>

      <Modal
        open={!!closing}
        onClose={() => setClosing(null)}
        title="How did it end?"
        size="sm"
      >
        {closing && (
          <div className="space-y-2">
            <p className="text-[12px] text-text-muted">
              {closing.job_title_snapshot || "This application"} at {sanitizeCompany(closing.company_snapshot)} moves to Closed.
            </p>
            {OUTCOMES.filter((o) => !o.offerOnly || closing.column === "offer").map((o) => (
              <Button
                key={o.value}
                variant="ghost"
                className="w-full justify-start"
                onClick={() => { const c = closing; setClosing(null); doMove(c, "closed", o.value) }}
              >
                {o.label}
              </Button>
            ))}
          </div>
        )}
      </Modal>
    </div>
  )
}

function Card({ card, busy, isDragging, onDragStart, onDragEnd, onMove }: {
  card: BoardCard
  busy: boolean
  isDragging: boolean
  onDragStart: () => void
  onDragEnd: () => void
  onMove: (to: BoardColumn) => void
}) {
  const next = targets(card.column)
  const note = card.column === "closed"
    ? OUTCOME_LABEL[card.outcome || "UNKNOWN"] || "Closed"
    : STATE_NOTE[card.current_state]
  const when = card.column === "saved" ? `Saved ${ago(card.created_at)}`
    : card.column === "applied" ? `Applied ${ago(card.submitted_at || card.last_state_change_at)}`
    : `Updated ${ago(card.last_state_change_at)}`

  return (
    <li
      draggable={next.length > 0 && !busy}
      onDragStart={onDragStart}
      onDragEnd={onDragEnd}
      className={cn(
        "rounded-lg border bg-bg p-3 transition",
        next.length > 0 && "cursor-grab active:cursor-grabbing",
        isDragging ? "border-accent/30 opacity-40" : "border-border hover:border-border-hover",
        busy && "animate-pulse",
      )}
    >
      {card.job_id ? (
        <Link to={`/jobs/${card.job_id}`} className="line-clamp-2 text-[13px] font-medium leading-snug text-text-primary hover:text-accent-sub">
          {card.job_title_snapshot || "Role"}
        </Link>
      ) : (
        <span className="line-clamp-2 text-[13px] font-medium leading-snug text-text-primary">{card.job_title_snapshot || "Role"}</span>
      )}
      <div className="mt-0.5 truncate text-[12px] text-text-muted">
        {sanitizeCompany(card.company_snapshot)}{card.location ? ` · ${card.location}` : ""}
      </div>
      <div className="mt-2 flex flex-wrap items-center gap-1.5 text-[11px]">
        {note && <span className="rounded-md bg-white/[0.04] px-1.5 py-0.5 text-text-secondary">{note}</span>}
        <span className="text-text-faint">{when}</span>
        {card.job_closed_at && card.column !== "closed" && (
          <span className="rounded-md bg-amber/[0.08] px-1.5 py-0.5 text-amber">Posting closed</span>
        )}
      </div>

      <div className="mt-2.5 flex flex-wrap items-center gap-1.5">
        {card.column === "saved" && card.job_id && (
          <Link to={`/studio/${card.job_id}`} className="inline-flex min-h-[32px] items-center gap-1 rounded-md bg-accent/90 px-2.5 text-[11px] font-medium text-white transition hover:bg-accent">
            <Wand2 className="h-3 w-3" aria-hidden="true" /> Prepare
          </Link>
        )}
        {(card.column === "applied" || card.column === "interview") && (
          <Link to={`/opportunities?tab=interview&appId=${card.id}`} className="inline-flex min-h-[32px] items-center gap-1 rounded-md border border-border px-2.5 text-[11px] text-text-secondary transition hover:bg-white/[0.04]">
            <GraduationCap className="h-3 w-3" aria-hidden="true" /> Interview prep
          </Link>
        )}
        {card.url && (
          <a href={card.url} target="_blank" rel="noreferrer" className="inline-flex min-h-[32px] items-center gap-1 rounded-md px-2 text-[11px] text-text-muted transition hover:text-text-primary">
            Posting <ExternalLink className="h-3 w-3" aria-hidden="true" />
          </a>
        )}
        {next.length > 0 && (
          <label className="ml-auto">
            <span className="sr-only">Move {card.job_title_snapshot || "application"} to</span>
            <select
              value=""
              disabled={busy}
              onChange={(e) => e.target.value && onMove(e.target.value as BoardColumn)}
              className="min-h-[32px] rounded-md border border-border bg-bg-secondary px-2 text-[11px] text-text-secondary outline-none focus:border-accent/60"
            >
              <option value="">Move to…</option>
              {next.map((c) => <option key={c} value={c}>{COLUMNS.find((x) => x.key === c)!.label}</option>)}
            </select>
          </label>
        )}
      </div>
    </li>
  )
}
