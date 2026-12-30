import type { ReactNode } from "react"
import { ApplyrLogo } from "@/components/ui/logo"

/** A page outside the app shell: signing in, waiting for the server, page not found. */
export function PlainPage({ children }: { children: ReactNode }) {
  return (
    <div className="h-dvh overflow-y-auto bg-bg">
      <main className="mx-auto flex min-h-full max-w-[440px] flex-col justify-center gap-8 px-6 py-12">
        <ApplyrLogo showWordmark size="lg" />
        {children}
      </main>
    </div>
  )
}
