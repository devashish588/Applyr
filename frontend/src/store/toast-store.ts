import { create } from "zustand"

interface ToastState {
  text: string | null
  show: (text: string) => void
  close: () => void
}

/** One short message at a time, for a button whose place on the page can't show what went wrong. */
export const useToastStore = create<ToastState>((set) => ({
  text: null,
  show: (text) => set({ text }),
  close: () => set({ text: null }),
}))

export const showError = (text: string) => useToastStore.getState().show(text)
