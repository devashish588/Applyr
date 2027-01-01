import client from "./client"
import type { PipelineEvent } from "@/types/api"

export async function runPipeline(): Promise<{ run_id: string }> {
  const { data } = await client.post("/api/run-now")
  return data
}

export async function uploadJD(file: File): Promise<{ run_id: string; filename: string }> {
  const formData = new FormData()
  formData.append("file", file)
  const { data } = await client.post("/api/upload-jd", formData, {
    headers: { "Content-Type": "multipart/form-data" },
  })
  return data
}

export async function pasteJD(jdText: string): Promise<{ run_id: string }> {
  const { data } = await client.post("/api/paste-jd", { jd_text: jdText })
  return data
}

export async function fetchPipelineLogs(runId: string): Promise<Record<string, unknown>[]> {
  const { data } = await client.get(`/api/pipeline/logs/${runId}`)
  return data.events || []
}

export async function fetchRunLogs(): Promise<Record<string, unknown>[]> {
  const { data } = await client.get("/api/logs")
  return data.runs || []
}

export function createPipelineStream(runId: string): EventSource {
  return new EventSource(`/api/pipeline/stream/${runId}`)
}

const TERMINAL_STEPS = ["done", "error", "blocked", "timeout"]

/**
 * Follow a run's progress to its end. The server ends each stream after about
 * 25 seconds (Firebase Hosting cuts requests at 60s, and on Cloud Run an open
 * stream is what keeps the run's CPU on), and the browser reconnects by itself.
 * Stops at the run's last event, after a replay from the database (a complete
 * snapshot, nothing live to wait for), or when the server can't be reached.
 * Returns a function that stops following.
 */
export function followPipelineStream(runId: string, onEvent: (ev: PipelineEvent) => void): () => void {
  const es = createPipelineStream(runId)
  let failures = 0
  let finished = false
  let replayed = false
  es.onopen = () => { failures = 0 }
  es.onmessage = (e) => {
    let ev: PipelineEvent
    try { ev = JSON.parse(e.data) } catch { return }
    if (ev.replay) replayed = true
    if (TERMINAL_STEPS.includes(ev.step)) finished = true
    onEvent(ev)
    if (finished) es.close()
  }
  es.onerror = () => {
    // A stream the server ended on schedule lands here too; leaving it open lets the browser reconnect.
    failures += 1
    if (finished || replayed || failures >= 5) es.close()
  }
  return () => es.close()
}

export interface RunProgress {
  run: { run_id: string; running: boolean; scheduled: boolean; elapsed_seconds: number | null } | null
  events: PipelineEvent[]
  /** How it ended; null while it works. */
  final: PipelineEvent | null
}

/** The run in progress (or `runId`) and its steps after `after`, wherever the run is working. */
export async function fetchRunProgress(runId: string | null, after: number): Promise<RunProgress> {
  const { data } = await client.get("/api/pipeline/progress", { params: { run_id: runId ?? undefined, after } })
  return data
}
