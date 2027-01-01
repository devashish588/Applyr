import { useEffect } from "react"
import { Outlet, useLocation } from "react-router-dom"
import { AnimatePresence, motion, useReducedMotion } from "framer-motion"
import { AppSidebar } from "./app-sidebar"
import { RunBanner } from "./run-banner"
import { StatusBar } from "./status-bar"
import { Toast } from "./toast"
import { useRunWatcher } from "@/hooks/use-run-watcher"
import { CommandPalette } from "./command-palette"
import { useLayoutStore } from "@/store/layout-store"
import { cn } from "@/lib/utils"

// Below this width the full-label sidebar competes too much with page
// content (this is where the Topbar's own controls start getting cramped —
// see topbar.tsx's responsive classes). Auto-collapse to the icon rail;
// never force it back open, so a manual toggle on a wide window still wins.
const AUTO_COLLAPSE_WIDTH = 900

export function AppLayout() {
  const collapsed = useLayoutStore((s) => s.collapsed)
  const setSidebar = useLayoutStore((s) => s.setSidebar)
  const location = useLocation()
  const reduceMotion = useReducedMotion()
  useRunWatcher()

  useEffect(() => {
    const check = () => {
      if (window.innerWidth < AUTO_COLLAPSE_WIDTH) setSidebar(true)
    }
    check()
    window.addEventListener("resize", check)
    return () => window.removeEventListener("resize", check)
  }, [setSidebar])

  return (
    <div className="flex h-screen w-screen overflow-hidden bg-bg">
      <AppSidebar />
      <main
        className={cn(
          "flex min-w-0 flex-1 flex-col overflow-hidden transition-[margin] duration-200",
          collapsed ? "ml-[52px]" : "ml-[220px]"
        )}
      >
        <RunBanner />
        <div className="flex min-h-0 flex-1 flex-col">
          <AnimatePresence mode="wait" initial={false}>
            <motion.div
              key={location.pathname}
              initial={reduceMotion ? false : { opacity: 0, y: 6 }}
              animate={{ opacity: 1, y: 0 }}
              exit={reduceMotion ? undefined : { opacity: 0, y: -6 }}
              transition={{ duration: 0.16, ease: "easeOut" }}
              className="flex min-h-0 flex-1 flex-col"
            >
              <Outlet />
            </motion.div>
          </AnimatePresence>
        </div>
        <StatusBar />
      </main>
      <CommandPalette />
      <Toast />
    </div>
  )
}