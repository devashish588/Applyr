import client from "@/api/client"

/** Save a file the server makes. A failure arrives as a file too, so its message is read out of it. */
export async function download(url: string, name: string): Promise<void> {
  try {
    const { data } = await client.get(url, { responseType: "blob", timeout: 90000 })
    saveAs(data, name)
  } catch (e) {
    const err = e as { response?: { data?: unknown } }
    if (err.response?.data instanceof Blob) {
      try { err.response.data = JSON.parse(await err.response.data.text()) } catch { err.response.data = undefined }
    }
    throw e
  }
}

export function saveAs(data: Blob, name: string): void {
  const a = document.createElement("a")
  a.href = URL.createObjectURL(data)
  a.download = name
  a.click()
  setTimeout(() => URL.revokeObjectURL(a.href), 1000)
}
