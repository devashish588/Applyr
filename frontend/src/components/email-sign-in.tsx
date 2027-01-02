import { useState } from "react"
import { Link } from "react-router-dom"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { emailSignIn } from "@/api/auth"
import { apiError } from "@/api/contacts"
import { Button } from "@/components/ui/button"

const fieldCls = "h-11 w-full rounded-lg border border-border bg-white/[0.02] px-3 text-[14px] text-text-primary outline-none placeholder:text-text-faint focus:border-accent/60"

/** Sign in, or create an account, with an email and a password. */
export function EmailSignIn() {
  const qc = useQueryClient()
  const [creating, setCreating] = useState(false)
  const [name, setName] = useState("")
  const [email, setEmail] = useState("")
  const [password, setPassword] = useState("")
  const submit = useMutation({
    mutationFn: () => emailSignIn(creating ? "register" : "login", { name, email, password }),
    onSuccess: () => qc.invalidateQueries({ queryKey: ["auth", "me"] }),
  })
  const swap = () => { setCreating(!creating); submit.reset() }

  return (
    <form className="space-y-3" onSubmit={(e) => { e.preventDefault(); submit.mutate() }}>
      {creating && (
        <div>
          <label htmlFor="si-name" className="mb-1 block text-[12px] font-medium text-text-secondary">Your name</label>
          <input id="si-name" autoComplete="name" required value={name} onChange={(e) => setName(e.target.value)} className={fieldCls} />
        </div>
      )}
      <div>
        <label htmlFor="si-email" className="mb-1 block text-[12px] font-medium text-text-secondary">Email</label>
        <input id="si-email" type="email" autoComplete="email" required value={email} onChange={(e) => setEmail(e.target.value)} className={fieldCls} />
      </div>
      <div>
        <label htmlFor="si-password" className="mb-1 block text-[12px] font-medium text-text-secondary">Password</label>
        <input id="si-password" type="password" required minLength={creating ? 8 : undefined}
          autoComplete={creating ? "new-password" : "current-password"} value={password}
          onChange={(e) => setPassword(e.target.value)} className={fieldCls} />
        {creating && <p className="mt-1 text-[12px] text-text-secondary">At least 8 characters.</p>}
      </div>
      {submit.isError && <p role="alert" className="text-[13px] text-coral">{apiError(submit.error, "Couldn't sign you in. Try again.")}</p>}
      <Button type="submit" size="lg" className="h-11 w-full" loading={submit.isPending}>
        {creating ? "Create account" : "Sign in"}
      </Button>
      {!creating && <Link to="/forgot-password" className="inline-block text-[13px] text-accent-sub hover:underline">Forgot your password?</Link>}
      <p className="text-[13px] text-text-secondary">
        {creating ? "Already have an account?" : "New here?"}{" "}
        <button type="button" onClick={swap} className="font-medium text-accent-sub hover:text-text-primary">
          {creating ? "Sign in" : "Create an account"}
        </button>
      </p>
    </form>
  )
}
