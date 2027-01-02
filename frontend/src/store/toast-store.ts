import { create } from "zustand"

interface Toast {
  text: string
  /** "error": something failed. "done": it worked, usually with a way back. */
  kind: "error" | "done"
  action?: { label: string; run: () => void }
}

interface ToastState {
  toast: Toast | null
  show: (toast: Toast) => void
  close: () => void
}

/** One short message at a time, for a button whose place on the page can't show what happened. */
export const useToastStore = create<ToastState>((set) => ({
  toast: null,
  show: (toast) => set({ toast }),
  close: () => set({ toast: null }),
}))

export const showError = (text: string) => useToastStore.getState().show({ text, kind: "error" })
export const showDone = (text: string, undo?: () => void) =>
  useToastStore.getState().show({ text, kind: "done", action: undo && { label: "Undo", run: undo } })
