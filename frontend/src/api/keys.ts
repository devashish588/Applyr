import client from "./client"

export type AIProvider = "groq" | "openrouter" | "gemini"

export interface ProviderKeyStatus {
  configured: boolean
  /** Whose key AI calls use right now: yours, the server's, or none. */
  source: "user" | "server" | null
  masked_key: string | null
  env_var: string
}

export interface ApiKeyStatus {
  configured: boolean
  providers: Record<AIProvider, ProviderKeyStatus>
}

export async function fetchApiKeys(): Promise<ApiKeyStatus> {
  const { data } = await client.get("/api/user/api-key")
  return data
}

export async function saveApiKey(provider: AIProvider, api_key: string): Promise<{ message: string; masked_key: string }> {
  const { data } = await client.post("/api/user/api-key", { provider, api_key }, { timeout: 20000 })
  return data
}

export async function removeApiKey(provider: AIProvider): Promise<void> {
  await client.delete("/api/user/api-key", { params: { provider } })
}
