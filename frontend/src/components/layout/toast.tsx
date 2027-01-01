import { useEffect } from "react"
import { X } from "lucide-react"
import { useToastStore } from "@/store/toast-store"

export function Toast() {
  const { text, close } = useToastStore()
  useEffect(() => {
    if (!text) return
    const t = setTimeout(close, 8000)
    return () => clearTimeout(t)
  }, [text, close])
  return (
    <div role="alert" className="pointer-events-none fixed inset-x-0 bottom-10 z-50 flex justify-center px-4">
      {text && (
        <div className="pointer-events-auto flex max-w-md items-start gap-3 rounded-xl border border-coral/30 bg-bg-tertiary px-4 py-3 text-[13px] text-text-primary shadow-lg">
          <span className="min-w-0">{text}</span>
          <button type="button" aria-label="Close" onClick={close} className="shrink-0 text-text-secondary hover:text-text-primary"><X className="h-4 w-4" aria-hidden /></button>
        </div>
      )}
    </div>
  )
}
