import { useState } from "react"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { KeyRound, Check, ExternalLink } from "lucide-react"
import type { AxiosError } from "axios"
import { Button } from "@/components/ui/button"
import { cn } from "@/lib/utils"
import { fetchApiKeys, removeApiKey, saveApiKey, type AIProvider } from "@/api/keys"

const PROVIDERS: { id: AIProvider; name: string; hint: string; url: string; placeholder: string }[] = [
  { id: "groq", name: "Groq", hint: "Free tier, fastest. Used first.", url: "https://console.groq.com/keys", placeholder: "gsk_…" },
  { id: "openrouter", name: "OpenRouter", hint: "One key for many models.", url: "https://openrouter.ai/settings/keys", placeholder: "sk-or-…" },
  { id: "gemini", name: "Google Gemini", hint: "Free tier backup.", url: "https://aistudio.google.com/apikey", placeholder: "AIza…" },
]

function errorText(e: unknown): string {
  const ax = e as AxiosError<{ error?: string }>
  if (ax?.response?.status === 401) return "Sign in to save your own keys."
  return ax?.response?.data?.error || "Could not save the key."
}

export function AIKeysCard() {
  const qc = useQueryClient()
  const { data, error, isLoading } = useQuery({
    queryKey: ["api-keys"],
    queryFn: fetchApiKeys,
    // Retry while the backend starts up, but not when signed out.
    retry: (count, err) => (err as AxiosError)?.response?.status !== 401 && count < 3,
  })
  const signedOut = (error as AxiosError | null)?.response?.status === 401
  const [drafts, setDrafts] = useState<Partial<Record<AIProvider, string>>>({})
  const [feedback, setFeedback] = useState<Partial<Record<AIProvider, { ok: boolean; text: string }>>>({})

  const refresh = () => {
    qc.invalidateQueries({ queryKey: ["api-keys"] })
    qc.invalidateQueries({ queryKey: ["setupStatus"] })
    qc.invalidateQueries({ queryKey: ["systemStatus"] })
  }
  const save = useMutation({
    mutationFn: ({ provider, key }: { provider: AIProvider; key: string }) => saveApiKey(provider, key),
    onSuccess: (res, { provider }) => {
      setDrafts((d) => ({ ...d, [provider]: "" }))
      setFeedback((f) => ({ ...f, [provider]: { ok: true, text: res.message || "Saved" } }))
      refresh()
    },
    onError: (e, { provider }) => setFeedback((f) => ({ ...f, [provider]: { ok: false, text: errorText(e) } })),
  })
  const remove = useMutation({
    mutationFn: (provider: AIProvider) => removeApiKey(provider),
    onSuccess: (_r, provider) => {
      setFeedback((f) => ({ ...f, [provider]: { ok: true, text: "Your key was removed" } }))
      refresh()
    },
  })

  return (
    <div className="rounded-xl border border-border bg-bg-secondary p-5 space-y-4">
      <div>
        <div className="text-[11px] font-medium uppercase tracking-wider text-text-muted flex items-center gap-2">
          <KeyRound className="h-3.5 w-3.5 text-accent" /> AI provider keys
        </div>
        <p className="mt-1.5 text-[12px] text-text-muted">
          With one key, AI scores your jobs and writes your letters. Without one you get basic scores and plain letters. Keys are checked with the provider, stored encrypted,
          and used before any key on the server.
        </p>
      </div>

      {signedOut && (
        <p className="rounded-lg border border-amber/20 bg-amber/[0.05] px-3 py-2 text-[12px] text-amber">
          Sign in to save your own keys.
        </p>
      )}

      <div className="space-y-3">
        {PROVIDERS.map((p) => {
          const st = data?.providers?.[p.id]
          const draft = drafts[p.id] || ""
          const fb = feedback[p.id]
          const busy = save.isPending && save.variables?.provider === p.id
          return (
            <div key={p.id} className="rounded-lg border border-border/60 bg-white/[0.01] p-3">
              <div className="flex items-center justify-between gap-2">
                <div className="min-w-0">
                  <div className="flex items-center gap-2 text-[13px] font-medium text-text-primary">
                    {p.name}
                    <a href={p.url} target="_blank" rel="noreferrer" className="inline-flex items-center gap-0.5 text-[11px] font-normal text-accent-sub hover:text-text-primary">
                      Get a key <ExternalLink className="h-2.5 w-2.5" />
                    </a>
                  </div>
                  <p className="text-[11px] text-text-faint">{p.hint}</p>
                </div>
                <span className={cn("shrink-0 rounded-md px-2 py-0.5 text-[10px] font-medium",
                  st?.source === "user" ? "bg-green/[0.08] text-green"
                    : st?.source === "server" ? "bg-white/[0.04] text-text-secondary"
                      : "bg-white/[0.03] text-text-faint")}>
                  {isLoading ? "…" : !data && !signedOut ? "Unavailable" : st?.source === "user" ? `Your key ${st.masked_key ?? ""}` : st?.source === "server" ? "Server key" : "Not set"}
                </span>
              </div>
              {!signedOut && (
                <form
                  className="mt-2.5 flex gap-2"
                  onSubmit={(e) => { e.preventDefault(); if (draft.trim()) save.mutate({ provider: p.id, key: draft.trim() }) }}
                >
                  <label htmlFor={`key-${p.id}`} className="sr-only">{p.name} API key</label>
                  <input
                    id={`key-${p.id}`}
                    type="password"
                    autoComplete="off"
                    spellCheck={false}
                    value={draft}
                    onChange={(e) => setDrafts((d) => ({ ...d, [p.id]: e.target.value }))}
                    placeholder={st?.source === "user" ? "Paste a new key to replace yours" : p.placeholder}
                    className="h-8 min-w-0 flex-1 rounded-lg border border-border bg-white/[0.02] px-2.5 font-mono text-xs text-text-primary outline-none placeholder:font-sans placeholder:text-text-faint focus:border-accent/60"
                  />
                  <Button type="submit" size="sm" loading={busy} disabled={!draft.trim() || busy}>
                    {busy ? "Checking" : "Save"}
                  </Button>
                  {st?.source === "user" && (
                    <Button type="button" size="sm" variant="ghost" onClick={() => remove.mutate(p.id)} disabled={remove.isPending}>
                      Remove
                    </Button>
                  )}
                </form>
              )}
              {fb && (
                <p role="status" className={cn("mt-1.5 flex items-center gap-1 text-[11px]", fb.ok ? "text-green" : "text-coral")}>
                  {fb.ok && <Check className="h-3 w-3" />}{fb.text}
                </p>
              )}
            </div>
          )
        })}
      </div>
    </div>
  )
}
