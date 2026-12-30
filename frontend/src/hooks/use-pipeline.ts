import { useCallback } from "react"
import { useNavigate } from "react-router-dom"
import { useQueryClient } from "@tanstack/react-query"
import { runPipeline, followPipelineStream } from "@/api/pipeline"
import { usePipelineStore } from "@/store/pipeline-store"
import type { PipelineEvent } from "@/types/api"

export function usePipeline() {
  const queryClient = useQueryClient()
  const navigate = useNavigate()
  const { isRunning, runId, currentStep, currentPct, currentMsg, events, error, startRun, addEvent, reset } = usePipelineStore()

  const start = useCallback(async () => {
    try {
      const result = await runPipeline()
      const id = result.run_id
      startRun(id)
      // Immediate navigation to dedicated status page (authoritative run_id)
      navigate(`/pipeline/${id}`)

      // Stays open while Applyr is open in the tab, even on other pages, which
      // on Cloud Run is what keeps the run's CPU on.
      followPipelineStream(id, (event: PipelineEvent) => {
        // A replay means the run page's own stream already showed this run.
        if (!event.replay) addEvent(event)
        if (["done", "error", "blocked"].includes(event.step)) {
          queryClient.invalidateQueries({ queryKey: ["jobs"] })
          queryClient.invalidateQueries({ queryKey: ["latest-run"] })
          queryClient.invalidateQueries({ queryKey: ["analytics"] })
          queryClient.invalidateQueries({ queryKey: ["emailDrafts"] })
          queryClient.invalidateQueries({ queryKey: ["recruiters"] })
        }
      })
    } catch (err: any) {
      const msg = err?.response?.data?.error || String(err)
      if (msg.includes("already running") || err?.response?.status === 409) {
        // Another run (often the scheduled one) holds the lock: not a failure.
        const activeId = usePipelineStore.getState().runId
        if (activeId) navigate(`/pipeline/${activeId}`)
        addEvent({ step: "blocked", msg: "Discovery is already running (scheduled run). New jobs appear when it finishes.", pct: 0, agent: "", status: "blocked" })
        return
      }
      addEvent({ step: "error", msg, pct: 0, agent: "", status: "error" })
    }
  }, [startRun, addEvent, queryClient, navigate])

  return { isRunning, runId, currentStep, currentPct, currentMsg, events, error, start, reset }
}
