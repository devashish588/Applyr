import { useEffect, useState } from "react"
import { useQueryClient } from "@tanstack/react-query"
import { fetchRunProgress } from "@/api/pipeline"
import { usePipelineStore } from "@/store/pipeline-store"

const WORKING_MS = 2500
const IDLE_MS = 20000

let lookNow: () => void = () => {}
/** Ask for progress right away instead of at the next turn. */
export const pokeRunWatcher = () => lookNow()

/** Everything a run can change on other pages. */
const CHANGED = ["jobs", "latest-run", "analytics", "emailDrafts", "recruiters", "today", "contactQueue", "funded", "diversity", "coming-up"]

/**
 * Keeps the run store up to date, for every page. Finds runs this tab didn't start too (the
 * schedule's, another tab's, one from before a reload), because it reads what runs save.
 */
export function useRunWatcher() {
  const qc = useQueryClient()
  useEffect(() => {
    let timer: ReturnType<typeof setTimeout> | undefined
    let busy = false
    let again = false
    let stopped = false
    let missed = 0

    const look = async () => {
      clearTimeout(timer)
      if (busy) { again = true; return }
      // A hidden tab keeps asking while a run works: the free server sleeps, and ends the run, when nobody does.
      if (!document.hidden || usePipelineStore.getState().isRunning) {
        busy = true
        const before = usePipelineStore.getState()
        const askedFor = before.isRunning ? before.runId : null
        try {
          const progress = await fetchRunProgress(askedFor, askedFor ? before.lastEventId : 0)
          if (stopped) return
          missed = 0
          usePipelineStore.getState().setUnreachable(false)
          usePipelineStore.getState().apply(progress, askedFor)
          const now = usePipelineStore.getState()
          const saved = progress.events.some((e) => e.step === "jobs_saved")
          if (askedFor && !now.isRunning) CHANGED.forEach((k) => qc.invalidateQueries({ queryKey: [k] }))
          else if (saved) qc.invalidateQueries({ queryKey: ["jobs"] })
        } catch {
          // Asleep, restarting or offline: the next turn asks again.
          missed += 1
          if (missed >= 3) usePipelineStore.getState().setUnreachable(true)
        } finally {
          busy = false
        }
      }
      if (stopped) return
      const soon = again
      again = false
      timer = setTimeout(look, soon ? 0 : usePipelineStore.getState().isRunning ? WORKING_MS : IDLE_MS)
    }

    lookNow = look
    const onShow = () => { if (!document.hidden) look() }
    document.addEventListener("visibilitychange", onShow)
    look()
    return () => {
      stopped = true
      clearTimeout(timer)
      document.removeEventListener("visibilitychange", onShow)
      lookNow = () => {}
    }
  }, [qc])
}

/** Seconds since `startedAt`, ticking while `on`. */
export function useElapsed(startedAt: number | null, on: boolean): number {
  const [now, setNow] = useState(Date.now())
  useEffect(() => {
    if (!on) return
    setNow(Date.now())
    const t = setInterval(() => setNow(Date.now()), 1000)
    return () => clearInterval(t)
  }, [on, startedAt])
  return startedAt ? Math.max(0, (now - startedAt) / 1000) : 0
}
