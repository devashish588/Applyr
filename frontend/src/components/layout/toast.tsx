import { useEffect } from "react"
import { X } from "lucide-react"
import { useToastStore } from "@/store/toast-store"
import { cn } from "@/lib/utils"

export function Toast() {
  const { toast, close } = useToastStore()
  useEffect(() => {
    if (!toast) return
    const t = setTimeout(close, 8000)
    return () => clearTimeout(t)
  }, [toast, close])
  const action = toast?.action
  return (
    <div role={toast?.kind === "done" ? "status" : "alert"} className="pointer-events-none fixed inset-x-0 bottom-20 z-[70] flex justify-center px-4 lg:bottom-10">
      {toast && (
        <div className={cn("pointer-events-auto flex max-w-md items-center gap-3 rounded-xl border bg-bg-tertiary px-4 py-3 text-[13px] text-text-primary shadow-lg",
          toast.kind === "error" ? "border-coral/30" : "border-border")}>
          <span className="min-w-0">{toast.text}</span>
          {action && <button type="button" onClick={() => { close(); action.run() }} className="shrink-0 font-medium text-accent-sub hover:underline">{action.label}</button>}
          <button type="button" aria-label="Close" onClick={close} className="shrink-0 text-text-secondary hover:text-text-primary"><X className="h-4 w-4" aria-hidden /></button>
        </div>
      )}
    </div>
  )
}
