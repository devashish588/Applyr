import { useEffect, useState } from "react"
import { Outlet } from "react-router-dom"
import { useAuth } from "@/hooks/use-auth"
import { PlainPage } from "@/components/layout/plain-page"
import { Button } from "@/components/ui/button"
import SignInPage from "@/pages/sign-in"

/** Everything behind it needs an account, unless the server runs without sign-in (a local install). */
export function AuthGate() {
  const { data: auth, fetchStatus } = useAuth()
  if (!auth) return <WaitingForServer offline={fetchStatus === "paused"} />
  if (!auth.authenticated && auth.login_required) return <SignInPage />
  try { sessionStorage.removeItem("applyr.ended") } catch { /* storage blocked */ }
  return <Outlet />
}

/** The free server sleeps after 15 quiet minutes and takes up to a minute to start. useAuth keeps asking. */
function WaitingForServer({ offline }: { offline: boolean }) {
  const [seconds, setSeconds] = useState(0)
  useEffect(() => {
    const timer = setInterval(() => setSeconds((s) => s + 1), 1000)
    return () => clearInterval(timer)
  }, [])

  let title = "Loading Applyr…"
  let text = ""
  if (offline) {
    title = "You're offline"
    text = "Applyr will load when your connection is back."
  } else if (seconds >= 120) {
    title = "The server isn't answering"
    text = "Applyr is still trying. If this goes on, come back in a few minutes."
  } else if (seconds >= 3) {
    title = "Waking the server…"
    text = "It goes to sleep when nobody is using it. Waking it can take a minute."
  }

  return (
    <PlainPage>
      <div role="status" className="min-h-[60px] space-y-2">
        <h1 className="text-[18px] font-semibold tracking-tight">{title}</h1>
        {text && <p className="text-[14px] text-text-secondary">{text}</p>}
      </div>
      {!offline && seconds >= 120 && (
        <Button variant="secondary" size="lg" className="self-start" onClick={() => window.location.reload()}>
          Reload
        </Button>
      )}
    </PlainPage>
  )
}
