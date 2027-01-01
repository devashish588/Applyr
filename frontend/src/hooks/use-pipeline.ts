import { useCallback } from "react"
import { useNavigate } from "react-router-dom"
import { runPipeline, followPipelineStream } from "@/api/pipeline"
import { usePipelineStore } from "@/store/pipeline-store"
import { pokeRunWatcher } from "@/hooks/use-run-watcher"

export function usePipeline() {
  const navigate = useNavigate()
  const { isStarting, isRunning, runId, currentStep, currentPct, currentMsg, events, error, beginStart, startRun, addEvent, reset } = usePipelineStore()

  const start = useCallback(async () => {
    beginStart()
    try {
      const { run_id } = await runPipeline()
      startRun(run_id)
      navigate(`/pipeline/${run_id}`)
      pokeRunWatcher()
      // The watcher shows the steps. This stream stays open while Applyr is open in the tab, which on
      // Cloud Run is what keeps the run's CPU on, and each message says there is something new to show.
      followPipelineStream(run_id, pokeRunWatcher)
    } catch (err: any) {
      const msg = err?.response?.data?.error || (err?.response ? "Discovery couldn't start. Try again in a minute."
        : "Couldn't reach the server. Check your connection and try again.")
      const isBusy = err?.response?.status === 409
      addEvent({ step: isBusy ? "busy" : "error", msg, pct: 0, agent: "", status: isBusy ? "busy" : "error" })
      // Another run is in progress: not a failure. Show that one, when it is this person's to see.
      const activeId = isBusy && err.response.data?.run_id
      if (activeId) {
        reset()
        navigate(`/pipeline/${activeId}`)
        pokeRunWatcher()
      }
    }
  }, [beginStart, startRun, addEvent, reset, navigate])

  return { isStarting, isRunning: isRunning || isStarting, runId, currentStep, currentPct, currentMsg, events, error, start, reset }
}
