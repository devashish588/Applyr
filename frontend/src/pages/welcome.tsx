import { useEffect, useRef, useState } from "react"
import { Link, useNavigate } from "react-router-dom"
import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query"
import { CheckCircle2, FileUp, Rocket } from "lucide-react"
import { apiError } from "@/api/contacts"
import { fetchOnboarding, type Onboarding, type OnboardingDetails } from "@/api/onboarding"
import { uploadMasterResume } from "@/api/resume"
import { updateProfile } from "@/api/settings"
import { useAuth } from "@/hooks/use-auth"
import { usePipeline } from "@/hooks/use-pipeline"
import { PlainPage } from "@/components/layout/plain-page"
import { AIKeysCard } from "@/components/settings/ai-keys-card"
import { Button } from "@/components/ui/button"
import { LoadError } from "@/components/ui/load-error"
import { cn } from "@/lib/utils"

const SKIP_KEY = "applyr-skip-welcome"
/** For this browser tab only, so the next visit offers it again. */
export const welcomeSkipped = () => { try { return !!sessionStorage.getItem(SKIP_KEY) } catch { return false } }
const skipWelcome = () => { try { sessionStorage.setItem(SKIP_KEY, "1") } catch { /* storage blocked */ } }

const fieldCls = "h-10 w-full rounded-lg border border-border bg-white/[0.02] px-3 text-[13px] text-text-primary outline-none placeholder:text-text-faint focus:border-accent/60"
const splitList = (s: string) => s.split(/[,\n]/).map((x) => x.trim()).filter(Boolean)
const count = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`

/** First visit: add a resume, check the details read from it, start the first search. */
export default function WelcomePage() {
  const { data, error, refetch } = useQuery({ queryKey: ["onboarding"], queryFn: fetchOnboarding, staleTime: 0 })
  const [changingResume, setChangingResume] = useState(false)

  if (error && !data) return <PlainPage><LoadError what="your setup" onRetry={() => refetch()} /></PlainPage>
  if (!data) return <PlainPage><p role="status" className="text-[14px] text-text-secondary">Loading…</p></PlainPage>

  const onResume = data.step === "resume" || changingResume
  return (
    <PlainPage>
      <p className="text-[12px] font-medium text-text-secondary">Step {onResume ? 1 : 2} of 2</p>
      {onResume
        ? <AddResume onDone={() => setChangingResume(false)} />
        : <CheckDetails data={data} onChangeResume={() => setChangingResume(true)} />}
      <Link to="/" onClick={skipWelcome} className="self-start text-[13px] text-text-secondary hover:text-text-primary">
        Skip for now
      </Link>
    </PlainPage>
  )
}

function AddResume({ onDone }: { onDone: () => void }) {
  const qc = useQueryClient()
  const input = useRef<HTMLInputElement>(null)
  const [over, setOver] = useState(false)
  const upload = useMutation({
    mutationFn: uploadMasterResume,
    onSuccess: async () => {
      await qc.invalidateQueries()
      onDone()
    },
  })
  const take = (file?: File | null) => { if (file && !upload.isPending) upload.mutate(file) }

  return (
    <div className="space-y-5">
      <div className="space-y-2">
        <h1 className="text-balance text-[24px] font-semibold leading-tight tracking-tight">Start with your resume</h1>
        <p className="text-[14px] text-text-secondary">Applyr reads it and fills in your details, so you don't have to type them.</p>
      </div>
      <button
        type="button"
        disabled={upload.isPending}
        onClick={() => input.current?.click()}
        onDragOver={(e) => { e.preventDefault(); setOver(true) }}
        onDragLeave={() => setOver(false)}
        onDrop={(e) => { e.preventDefault(); setOver(false); take(e.dataTransfer.files[0]) }}
        className={cn("flex w-full flex-col items-center gap-2 rounded-xl border border-dashed px-6 py-10 transition-colors",
          over ? "border-accent bg-accent/[0.06]" : "border-border hover:border-accent/60")}
      >
        <FileUp className="h-6 w-6 text-accent-sub" aria-hidden />
        <span role="status" className="text-[14px] font-medium text-text-primary">
          {upload.isPending ? "Reading your resume…" : "Choose your resume"}
        </span>
        <span className="text-[12px] text-text-secondary">
          {upload.isPending ? "This can take up to a minute." : "PDF, Word or text. You can also drop the file here."}
        </span>
      </button>
      <input ref={input} type="file" accept=".pdf,.docx,.doc,.txt" className="sr-only" aria-label="Resume file" tabIndex={-1}
        onChange={(e) => { take(e.target.files?.[0]); e.target.value = "" }} />
      {upload.isError && (
        <p role="alert" className="text-[13px] text-coral">
          {apiError(upload.error, "Couldn't read that file. Try another one.")} A scanned picture of a resume can't be read; use the original PDF or Word file.
        </p>
      )}
    </div>
  )
}

function CheckDetails({ data, onChangeResume }: { data: Onboarding; onChangeResume: () => void }) {
  const qc = useQueryClient()
  const navigate = useNavigate()
  const { start } = usePipeline()
  const signedIn = !!useAuth().data?.authenticated
  const [d, setD] = useState<OnboardingDetails>(data.details)
  const [roles, setRoles] = useState(data.details.target_roles.join(", "))
  const [places, setPlaces] = useState(data.details.target_locations.join(", "))
  // A new resume brings new answers.
  const filename = data.resume?.filename
  useEffect(() => {
    setD(data.details)
    setRoles(data.details.target_roles.join(", "))
    setPlaces(data.details.target_locations.join(", "))
  }, [filename]) // eslint-disable-line react-hooks/exhaustive-deps

  const begin = useMutation({
    mutationFn: () => updateProfile({
      personal: { name: d.name.trim(), phone: d.phone.trim(), city: d.city.trim(), linkedin: d.linkedin.trim(), github: d.github.trim(), portfolio: d.portfolio.trim() },
      target_roles: splitList(roles), target_locations: splitList(places),
      remote_ok: d.remote_ok, fulltime_only: d.fulltime_only, experience_level: d.experience_level,
    }),
    onSuccess: async () => {
      qc.removeQueries({ queryKey: ["onboarding"] })
      qc.invalidateQueries({ queryKey: ["profile"] })
      // Where a refused start explains itself; a started run opens its own page.
      navigate("/discover?tab=sources")
      await start()
    },
  })
  const r = data.resume
  const text = (id: "name" | "phone" | "city" | "linkedin" | "github", label: string, extra = {}) => (
    <div>
      <label htmlFor={`w-${id}`} className="mb-1 block text-[12px] font-medium text-text-secondary">{label}</label>
      <input id={`w-${id}`} value={d[id]} onChange={(e) => setD({ ...d, [id]: e.target.value })} className={fieldCls} {...extra} />
    </div>
  )

  return (
    <div className="space-y-6">
      <div className="space-y-2">
        <h1 className="text-balance text-[24px] font-semibold leading-tight tracking-tight">Check your details</h1>
        {r && (
          <p className="flex items-start gap-2 text-[13px] text-text-secondary">
            <CheckCircle2 className="mt-0.5 h-4 w-4 shrink-0 text-green" aria-hidden />
            <span className="min-w-0 [overflow-wrap:anywhere]">
              Read from {r.filename}: {[count(r.skills, "skill"), r.experience ? count(r.experience, "job") : "", r.projects ? count(r.projects, "project") : ""].filter(Boolean).join(", ")}.{" "}
              <button type="button" onClick={onChangeResume} className="font-medium text-accent-sub hover:text-text-primary">Use another resume</button>
            </span>
          </p>
        )}
      </div>
      <form className="space-y-4" onSubmit={(e) => { e.preventDefault(); begin.mutate() }}>
        {text("name", "Name", { required: true, autoComplete: "name" })}
        <div className="grid gap-4 sm:grid-cols-2">
          {text("phone", "Phone", { type: "tel", autoComplete: "tel" })}
          {text("city", "Your city", { autoComplete: "address-level2" })}
          {text("linkedin", "LinkedIn")}
          {text("github", "GitHub")}
        </div>
        <div>
          <label htmlFor="w-roles" className="mb-1 block text-[12px] font-medium text-text-secondary">Jobs you want</label>
          <textarea id="w-roles" required rows={2} value={roles} onChange={(e) => setRoles(e.target.value)} className={cn(fieldCls, "h-auto py-2")} />
          <p className="mt-1 text-[12px] text-text-secondary">Separate with commas. Suggested from your skills, so remove any that don't fit.</p>
        </div>
        <div>
          <label htmlFor="w-places" className="mb-1 block text-[12px] font-medium text-text-secondary">Where you'd work</label>
          <input id="w-places" value={places} onChange={(e) => setPlaces(e.target.value)} placeholder="Bengaluru, Pune" className={fieldCls} />
        </div>
        <div>
          <label htmlFor="w-level" className="mb-1 block text-[12px] font-medium text-text-secondary">Experience</label>
          <select id="w-level" value={d.experience_level} onChange={(e) => setD({ ...d, experience_level: e.target.value as OnboardingDetails["experience_level"] })} className={fieldCls}>
            <option value="entry">Fresher or under 2 years</option>
            <option value="mid">2 to 5 years</option>
            <option value="senior">5 years or more</option>
          </select>
        </div>
        <div className="flex flex-wrap gap-x-6 gap-y-3">
          <label className="flex cursor-pointer items-center gap-2 text-[13px] text-text-secondary">
            <input type="checkbox" checked={d.remote_ok} onChange={(e) => setD({ ...d, remote_ok: e.target.checked })} className="h-4 w-4 accent-[var(--color-accent,#6366f1)]" />
            Remote jobs too
          </label>
          <label className="flex cursor-pointer items-center gap-2 text-[13px] text-text-secondary">
            <input type="checkbox" checked={!d.fulltime_only} onChange={(e) => setD({ ...d, fulltime_only: !e.target.checked })} className="h-4 w-4 accent-[var(--color-accent,#6366f1)]" />
            Internships too
          </label>
        </div>
        {begin.isError && <p role="alert" className="text-[13px] text-coral">{apiError(begin.error, "Couldn't save your details. Try again.")}</p>}
        <Button type="submit" size="lg" className="h-11 w-full gap-2" loading={begin.isPending} disabled={!splitList(roles).length}>
          <Rocket className="h-4 w-4" aria-hidden /> Find my jobs
        </Button>
      </form>
      {!data.ai_ready && signedIn && (
        <div className="space-y-3 border-t border-border pt-6">
          <p className="text-[13px] text-text-secondary">
            <span className="font-medium text-text-primary">Optional:</span> add a free AI key for better scores and cover letters. Without one, jobs get basic scores. You can add it later in Settings.
          </p>
          <AIKeysCard />
        </div>
      )}
    </div>
  )
}
