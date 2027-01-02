import { Link, useSearchParams } from "react-router-dom"
import { FileText, ListChecks, Search } from "lucide-react"
import { loginUrl } from "@/api/auth"
import { useAuth } from "@/hooks/use-auth"
import { EmailSignIn } from "@/components/email-sign-in"
import { PlainPage } from "@/components/layout/plain-page"

/** True when this tab was signed in and the session ran out (App.tsx), not when the person signed out. */
const sessionEnded = () => { try { return sessionStorage.getItem("applyr.ended") === "1" } catch { return false } }

/** Why the server sent someone back here (_sign_in_stopped in ui/app.py). */
const STOPPED: Record<string, string> = {
  cancelled: "Sign-in was cancelled. You can try again below.",
  expired: "That sign-in took too long or was opened twice. Please try again.",
  busy: "There have been too many sign-in attempts. Please try again in an hour.",
  password: "That email already has an account with a password. Sign in with it below.",
  no_password: "No account with a password has that Google address. If you first used the Google button, sign in with it below.",
  not_vouched: "Google doesn't run that address, so it can't confirm it's yours. Ask for a link instead.",
  failed: "Signing in with Google didn't work. Please try again in a minute.",
}

const STEPS = [
  { icon: Search, title: "Find", text: "Reads job boards and company pages, and scores each job against your resume." },
  { icon: FileText, title: "Prepare", text: "Drafts a tailored resume, a cover letter and an email for the jobs that fit." },
  { icon: ListChecks, title: "Track", text: "Keeps applications, interviews and follow-ups in one place." },
]

export default function SignInPage() {
  const reason = useSearchParams()[0].get("signin")
  const google = useAuth().data?.google ?? true
  const notice = reason ? (STOPPED[reason] ?? STOPPED.failed) : sessionEnded() ? "You were signed out. Sign in again to carry on." : null

  return (
    <PlainPage>
      <div className="space-y-3">
        <h1 className="text-balance text-[28px] font-semibold leading-tight tracking-tight">
          Find jobs that fit you, and apply with less work
        </h1>
        <p className="text-[14px] text-text-secondary">
          Applyr does the searching and the first drafts. You decide what gets sent.
        </p>
      </div>

      <div className="space-y-3">
        {notice && (
          <p role="alert" className="rounded-lg border border-amber/30 bg-amber-bg px-3.5 py-2.5 text-[13px] text-text-primary">
            {notice}
          </p>
        )}
        {google && <><a
          href={loginUrl()}
          className="flex h-11 w-full items-center justify-center gap-2.5 rounded-lg bg-white text-[14px] font-medium text-[#1F1F1F] transition-colors hover:bg-[#EDEEF0]"
        >
          <GoogleMark />
          Sign in with Google
        </a>
        <p className="text-[12px] text-text-secondary">
          Google shares only your name, email address and profile picture. Signing in doesn't let Applyr read your email.
        </p>
        <p className="pt-2 text-[12px] text-text-secondary">Or use your email:</p></>}
        <EmailSignIn />
      </div>

      <ul className="space-y-4 border-t border-border pt-6">
        {STEPS.map(({ icon: Icon, title, text }) => (
          <li key={title} className="flex gap-3">
            <Icon className="mt-0.5 h-4 w-4 shrink-0 text-accent-sub" aria-hidden="true" />
            <p className="text-[13px] text-text-secondary">
              <span className="font-medium text-text-primary">{title}.</span> {text}
            </p>
          </li>
        ))}
      </ul>
      <p className="text-[12px] text-text-secondary">
        Got an email from someone using Applyr? <Link to="/opt-out" className="text-accent-sub hover:underline">Stop them</Link> · <Link to="/privacy" className="text-accent-sub hover:underline">Your data</Link>
      </p>
    </PlainPage>
  )
}

function GoogleMark() {
  return (
    <svg viewBox="0 0 48 48" className="h-[18px] w-[18px]" aria-hidden="true">
      <path fill="#EA4335" d="M24 9.5c3.54 0 6.71 1.22 9.21 3.6l6.85-6.85C35.9 2.38 30.47 0 24 0 14.62 0 6.51 5.38 2.56 13.22l7.98 6.19C12.43 13.72 17.74 9.5 24 9.5z" />
      <path fill="#4285F4" d="M46.98 24.55c0-1.57-.15-3.09-.38-4.55H24v9.02h12.94c-.58 2.96-2.26 5.48-4.78 7.18l7.73 6c4.51-4.18 7.09-10.36 7.09-17.65z" />
      <path fill="#FBBC05" d="M10.53 28.59c-.48-1.45-.76-2.99-.76-4.59s.27-3.14.76-4.59l-7.98-6.19C.92 16.46 0 20.12 0 24c0 3.88.92 7.54 2.56 10.78l7.97-6.19z" />
      <path fill="#34A853" d="M24 48c6.48 0 11.93-2.13 15.89-5.81l-7.73-6c-2.15 1.45-4.92 2.3-8.16 2.3-6.26 0-11.57-4.22-13.47-9.91l-7.98 6.19C6.51 42.62 14.62 48 24 48z" />
    </svg>
  )
}
