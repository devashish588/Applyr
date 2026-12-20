import client from "./client"

export async function fetchStudio(jobId: number): Promise<any> {
  const { data } = await client.get(`/api/applications/studio/${jobId}`)
  return data.studio
}

export async function generateStudio(jobId: number): Promise<any> {
  const { data } = await client.post(`/api/applications/studio/${jobId}`, {}, { timeout: 60000 })
  return data.studio
}

export async function fetchStudioChat(jobId: number): Promise<any[]> {
  const { data } = await client.get(`/api/applications/studio/${jobId}/chat`)
  return data.messages
}

export async function sendStudioChatMessage(jobId: number, message: string): Promise<any> {
  const { data } = await client.post(`/api/applications/studio/${jobId}/chat`, { message }, { timeout: 60000 })
  return data
}

export async function fetchStudioVersions(jobId: number): Promise<any[]> {
  const { data } = await client.get(`/api/applications/studio/${jobId}/versions`)
  return data.versions
}

export async function restoreStudioVersion(jobId: number, studioRunId: number): Promise<any> {
  const { data } = await client.post(`/api/applications/studio/${jobId}/versions/${studioRunId}/restore`)
  return data
}
