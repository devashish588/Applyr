import { Play, UserPlus, MailPlus, Search, Loader2, FileText, LogOut } from "lucide-react"
import { Link, useNavigate } from "react-router-dom"
import { usePipeline } from "@/hooks/use-pipeline"
import { useLayoutStore } from "@/store/layout-store"
import { useAuth, useLogout } from "@/hooks/use-auth"
import { loginUrl } from "@/api/auth"

interface TopbarLink { to: string; label: string }

interface TopbarProps {
  title: string
  icon: React.ReactNode
  /** The sidebar page this one now lives under (PRD R11), shown as "Parent ›". */
  parent?: TopbarLink
  /** Pages merged into this one, shown as small links beside the title. */
  links?: TopbarLink[]
}

export function Topbar({ title, icon, parent, links }: TopbarProps) {
  const navigate = useNavigate()
  const { isRunning, start } = usePipeline()
  const setCommandOpen = useLayoutStore((s) => s.setCommandOpen)
  const { data: auth } = useAuth()
  const logoutMutation = useLogout()

  return (
    <div className="sticky top-0 z-10 flex items-center justify-between gap-2 border-b border-border bg-bg/80 px-3 py-2.5 backdrop-blur-xl sm:px-6">
      <div className="flex min-w-0 items-center gap-2.5">
        <span className="text-text-muted">{icon}</span>
        {parent && (
          <>
            <Link to={parent.to} className="shrink-0 text-[14px] font-medium tracking-tight text-text-muted transition hover:text-text-primary">
              {parent.label}
            </Link>
            <span className="text-text-faint" aria-hidden="true">›</span>
          </>
        )}
        <span className="truncate text-[14px] font-medium tracking-tight text-text-primary">{title}</span>
        {links && links.length > 0 && (
          <nav aria-label="Related pages" className="ml-2 hidden items-center gap-1 xl:flex">
            {links.map((l) => (
              <Link key={l.to} to={l.to}
                className="whitespace-nowrap rounded-md px-2 py-1 text-[12px] text-text-muted transition hover:bg-white/[0.04] hover:text-text-primary">
                {l.label}
              </Link>
            ))}
          </nav>
        )}
      </div>
      <div className="flex shrink-0 items-center gap-1.5">
        <button
          onClick={() => setCommandOpen(true)}
          className="flex items-center gap-2 rounded-lg border border-border bg-white/[0.02] px-2 py-1.5 text-[11px] text-text-muted transition-all hover:border-border-hover hover:text-text-secondary active:scale-[0.97] sm:px-3"
        >
          <Search className="h-3 w-3" />
          <span className="hidden sm:inline">Search</span>
          <kbd className="ml-1 hidden rounded bg-white/[0.04] px-1 py-0.5 font-mono text-[9px] text-text-faint md:inline">⌘K</kbd>
        </button>
        <div className="hidden items-center gap-1.5 lg:flex">
          <button
            onClick={() => navigate("/discover?tab=sources")}
            className="rounded-lg p-2 text-text-muted transition-all hover:bg-white/[0.03] hover:text-text-secondary active:scale-[0.97]"
            title="Pipeline"
          >
            <FileText className="h-3.5 w-3.5" />
          </button>
          <button
            onClick={() => navigate("/network")}
            className="rounded-lg p-2 text-text-muted transition-all hover:bg-white/[0.03] hover:text-text-secondary active:scale-[0.97]"
            title="Find Recruiters"
          >
            <UserPlus className="h-3.5 w-3.5" />
          </button>
          <button
            onClick={() => navigate("/settings")}
            className="rounded-lg p-2 text-text-muted transition-all hover:bg-white/[0.03] hover:text-text-secondary active:scale-[0.97]"
            title="Connect Gmail"
          >
            <MailPlus className="h-3.5 w-3.5" />
          </button>
        </div>
        <div className="mx-1 hidden h-4 w-px bg-border lg:block" />
        <button
          onClick={start}
          disabled={isRunning}
          className="flex items-center gap-1.5 rounded-lg bg-accent/90 px-2.5 py-1.5 text-[12px] font-medium text-white shadow-sm shadow-accent/10 transition-all hover:bg-accent hover:shadow-md hover:shadow-accent/15 active:scale-[0.98] disabled:cursor-not-allowed disabled:opacity-40 sm:px-3.5"
          aria-label={isRunning ? "Searching for jobs" : "Run Discovery"}
          title={isRunning ? "Searching…" : "Run Discovery"}
        >
          {isRunning ? (
            <>
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
              <span className="hidden sm:inline">Searching…</span>
            </>
          ) : (
            <>
              <Play className="h-3.5 w-3.5" />
              <span>Run<span className="hidden sm:inline"> Discovery</span></span>
            </>
          )}
        </button>
        <div className="mx-1 h-4 w-px bg-border" />
        {auth?.authenticated ? (
          <div className="flex items-center gap-1.5">
            <span
              className="hidden max-w-[140px] truncate text-[11px] text-text-muted md:inline"
              title={auth.user?.email}
            >
              {auth.user?.name || auth.user?.email}
            </span>
            <button
              onClick={() => logoutMutation.mutate()}
              disabled={logoutMutation.isPending}
              className="rounded-lg p-2 text-text-muted transition-all hover:bg-white/[0.03] hover:text-text-secondary active:scale-[0.97] disabled:opacity-40 disabled:active:scale-100"
              title={auth.user?.email ? `Sign out (${auth.user.email})` : "Sign out"}
            >
              <LogOut className="h-3.5 w-3.5" />
            </button>
          </div>
        ) : (
          <a
            href={loginUrl()}
            className="flex items-center gap-1.5 rounded-lg border border-border bg-white/[0.02] px-2 py-1.5 text-[11px] font-medium text-text-secondary transition-all hover:border-border-hover hover:text-text-primary active:scale-[0.97] sm:px-3"
            title="Sign in with Google"
          >
            <span className="hidden sm:inline">Sign in with Google</span>
            <span className="sm:hidden">Sign in</span>
          </a>
        )}
      </div>
    </div>
  )
}
