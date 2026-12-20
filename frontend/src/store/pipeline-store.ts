import { create } from "zustand"
import type { PipelineEvent } from "@/types/api"

interface PipelineState {
  isRunning: boolean
  runId: string | null
  events: PipelineEvent[]
  currentStep: string
  currentPct: number
  currentMsg: string
  error: string | null

  startRun: (runId: string) => void
  addEvent: (event: PipelineEvent) => void
  reset: () => void
}

export const usePipelineStore = create<PipelineState>((set) => ({
  isRunning: false,
  runId: null,
  events: [],
  currentStep: "",
  currentPct: 0,
  currentMsg: "Ready",
  error: null,

  startRun: (runId) =>
    set({
      isRunning: true,
      runId,
      events: [],
      currentStep: "init",
      currentPct: 0,
      currentMsg: "Initializing...",
      error: null,
    }),

  addEvent: (event) => {
    const rawPct = (event as any).pct
    const n = Number(rawPct ?? 0)
    const safePct = Number.isFinite(n) ? Math.max(0, Math.min(100, n)) : 0
    return set((state) => ({
      events: [...state.events, event],
      currentStep: event.step,
      currentPct: safePct,
      currentMsg: event.msg,
      isRunning: !["done", "error", "blocked", "timeout"].includes(event.step),
      error: event.step === "error" ? event.msg : state.error,
    }))
  },

  reset: () =>
    set({
      isRunning: false,
      runId: null,
      events: [],
      currentStep: "",
      currentPct: 0,
      currentMsg: "Ready",
      error: null,
    }),
}))
