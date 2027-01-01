import { create } from "zustand"
import type { PipelineEvent } from "@/types/api"
import type { RunProgress } from "@/api/pipeline"

interface PipelineState {
  /** Asked the server for a run and waiting for its answer (up to a minute if it was asleep). */
  isStarting: boolean
  isRunning: boolean
  runId: string | null
  /** Started by the schedule, not by someone pressing the button. */
  scheduled: boolean
  /** When the run began, on this device's clock. */
  startedAt: number | null
  /** The newest saved step seen, to ask only for later ones. */
  lastEventId: number
  events: PipelineEvent[]
  currentStep: string
  currentPct: number
  currentMsg: string
  error: string | null
  /** The server hasn't answered the last few times. */
  unreachable: boolean

  beginStart: () => void
  startRun: (runId: string) => void
  addEvent: (event: PipelineEvent) => void
  setUnreachable: (on: boolean) => void
  /** Add what the server reported. `askedFor` is the run the question was about: an answer about an older one is dropped. */
  apply: (progress: RunProgress, askedFor: string | null) => void
  reset: () => void
}

const idle = {
  isStarting: false, isRunning: false, runId: null, scheduled: false, startedAt: null, lastEventId: 0,
  events: [], currentStep: "", currentPct: 0, currentMsg: "Getting ready", error: null, unreachable: false,
}
const ENDS = ["done", "error", "blocked", "busy", "timeout"]

const pctOf = (e: PipelineEvent) => Math.max(0, Math.min(100, Number(e.pct) || 0))

function withEvents(s: Pick<PipelineState, "events" | "currentPct" | "currentMsg" | "currentStep" | "error" | "lastEventId">, added: PipelineEvent[]) {
  const last = added[added.length - 1]
  if (!last) return {}
  return {
    events: [...s.events, ...added],
    currentStep: last.step,
    currentMsg: last.msg,
    currentPct: added.reduce((top, e) => Math.max(top, pctOf(e)), s.currentPct),
    lastEventId: added.reduce((top, e) => Math.max(top, e.id ?? 0), s.lastEventId),
    error: last.step === "error" ? last.msg : s.error,
  }
}

export const usePipelineStore = create<PipelineState>((set) => ({
  ...idle,

  beginStart: () => set({ ...idle, isStarting: true, currentMsg: "Starting" }),

  startRun: (runId) =>
    set({ ...idle, isRunning: true, runId, startedAt: Date.now(), currentStep: "init", currentMsg: "Starting" }),

  addEvent: (event) =>
    set((s) => ({ ...withEvents(s, [event]), isStarting: false, isRunning: !ENDS.includes(event.step) })),

  apply: ({ run, events, final }, askedFor) =>
    set((s) => {
      if (!run || s.isStarting || (s.isRunning ? s.runId : null) !== askedFor) return {}
      const fresh = s.runId !== run.run_id
      const from = fresh ? { ...idle } : s
      return {
        ...(fresh ? idle : {}),
        runId: run.run_id,
        scheduled: run.scheduled,
        startedAt: run.elapsed_seconds == null ? from.startedAt ?? Date.now() : Date.now() - run.elapsed_seconds * 1000,
        ...withEvents(from, final ? [...events, final] : events),
        isRunning: run.running,
      }
    }),

  setUnreachable: (on) => set((s) => (s.unreachable === on ? s : { unreachable: on })),

  reset: () => set(idle),
}))
