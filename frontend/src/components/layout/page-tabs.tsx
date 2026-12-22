import { Link, useSearchParams } from "react-router-dom"
import { cn } from "@/lib/utils"

export interface PageTab { key: string; label: string }

/** Tabs for pages merged into one sidebar page (PRD R11), kept in ?tab= so links and Back work. */
export function usePageTab(tabs: PageTab[]) {
  const [params] = useSearchParams()
  const key = params.get("tab")
  return tabs.some((t) => t.key === key) ? key! : tabs[0].key
}

export function PageTabs({ tabs, label }: { tabs: PageTab[]; label: string }) {
  const active = usePageTab(tabs)
  return (
    <nav aria-label={label} className="flex gap-1 overflow-x-auto border-b border-border px-3 sm:px-6">
      {tabs.map((t, i) => {
        const on = t.key === active
        return (
          <Link
            key={t.key}
            to={i === 0 ? "?" : `?tab=${t.key}`}
            aria-current={on ? "page" : undefined}
            className={cn(
              "-mb-px inline-flex min-h-[40px] items-center whitespace-nowrap border-b-2 px-3 text-[13px] transition-colors",
              on ? "border-accent text-text-primary" : "border-transparent text-text-muted hover:text-text-primary",
            )}
          >
            {t.label}
          </Link>
        )
      })}
    </nav>
  )
}
