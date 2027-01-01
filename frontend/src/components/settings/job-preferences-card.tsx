import { useEffect, useState } from "react"
import { useMutation, useQueryClient } from "@tanstack/react-query"
import { Target, Check, AlertTriangle } from "lucide-react"
import { Button } from "@/components/ui/button"
import { LoadError } from "@/components/ui/load-error"
import { cn } from "@/lib/utils"
import { useProfile } from "@/hooks/use-settings"
import { updateProfile } from "@/api/settings"

// Values copied from the example profile.json that mean "not filled in yet".
const TEMPLATE = /^(your |e\.g\.|example)/i
const TEMPLATE_LOCATIONS = ["San Francisco", "New York"]

const splitList = (s: string) => s.split(/[,\n]/).map((x) => x.trim()).filter(Boolean)

const fieldCls = "h-8 w-full rounded-lg border border-border bg-white/[0.02] px-2.5 text-xs text-text-primary outline-none placeholder:text-text-faint focus:border-accent/60"

export function JobPreferencesCard() {
  const qc = useQueryClient()
  const { data: profile, isError, refetch } = useProfile()
  const [city, setCity] = useState("")
  const [roles, setRoles] = useState("")
  const [locations, setLocations] = useState("")
  const [remoteOk, setRemoteOk] = useState(true)
  const [internships, setInternships] = useState(true)
  const [level, setLevel] = useState<"entry" | "mid" | "senior">("entry")
  const [saved, setSaved] = useState(false)

  useEffect(() => {
    if (!profile) return
    const c = profile.personal?.city || ""
    setCity(TEMPLATE.test(c) ? "" : c)
    setRoles((profile.job_preferences?.target_roles || []).join(", "))
    setLocations((profile.job_preferences?.target_locations || []).join(", "))
    setRemoteOk(profile.job_preferences?.remote_ok ?? true)
    setInternships(!(profile.job_preferences?.fulltime_only ?? false))
    setLevel(profile.job_preferences?.experience_level ?? "entry")
  }, [profile])

  const looksLikeTemplate = !!profile && (
    TEMPLATE.test(profile.personal?.city || "") ||
    TEMPLATE_LOCATIONS.every((l) => (profile.job_preferences?.target_locations || []).includes(l))
  )

  const save = useMutation({
    mutationFn: () => updateProfile({
      personal: { city: city.trim() },
      target_roles: splitList(roles),
      target_locations: splitList(locations),
      remote_ok: remoteOk,
      fulltime_only: !internships,
      experience_level: level,
    }),
    onSuccess: () => {
      setSaved(true)
      setTimeout(() => setSaved(false), 2500)
      qc.invalidateQueries({ queryKey: ["profile"] })
    },
  })

  if (!profile) {
    return (
      <div className="rounded-xl border border-border bg-bg-secondary p-5">
        {isError ? <LoadError what="your job preferences" onRetry={() => refetch()} /> : <p role="status" className="text-[13px] text-text-secondary">Loading your job preferences…</p>}
      </div>
    )
  }

  return (
    <form
      className="rounded-xl border border-border bg-bg-secondary p-5 space-y-4"
      onSubmit={(e) => { e.preventDefault(); save.mutate() }}
    >
      <div>
        <div className="text-[11px] font-medium uppercase tracking-wider text-text-muted flex items-center gap-2">
          <Target className="h-3.5 w-3.5 text-accent" /> Job preferences
        </div>
        <p className="mt-1.5 text-[12px] text-text-muted">
          Where and what to search. Job boards search near your city, and jobs in your locations score higher.
        </p>
      </div>

      {looksLikeTemplate && (
        <p className="flex items-start gap-2 rounded-lg border border-amber/20 bg-amber/[0.05] px-3 py-2 text-[12px] text-amber">
          <AlertTriangle className="mt-0.5 h-3.5 w-3.5 shrink-0" />
          These are still the example values. Add your city and locations, or jobs near you will score low.
        </p>
      )}

      <div className="space-y-3">
        <div>
          <label htmlFor="pref-city" className="mb-1 block text-[11px] font-medium text-text-secondary">Your city</label>
          <input id="pref-city" value={city} onChange={(e) => setCity(e.target.value)} placeholder="Bengaluru" className={fieldCls} />
        </div>
        <div>
          <label htmlFor="pref-roles" className="mb-1 block text-[11px] font-medium text-text-secondary">Target roles</label>
          <input id="pref-roles" value={roles} onChange={(e) => setRoles(e.target.value)} placeholder="ML Engineer, Data Scientist, Backend Engineer" className={fieldCls} />
          <p className="mt-1 text-[11px] text-text-faint">Separate with commas. Your resume's roles are searched too.</p>
        </div>
        <div>
          <label htmlFor="pref-locs" className="mb-1 block text-[11px] font-medium text-text-secondary">Preferred locations</label>
          <input id="pref-locs" value={locations} onChange={(e) => setLocations(e.target.value)} placeholder="Bengaluru, Hyderabad, Remote" className={fieldCls} />
        </div>
        <div>
          <label htmlFor="pref-level" className="mb-1 block text-[11px] font-medium text-text-secondary">Experience level</label>
          <select id="pref-level" value={level} onChange={(e) => setLevel(e.target.value as typeof level)} className={fieldCls}>
            <option value="entry">Entry level / fresher (0–2 years)</option>
            <option value="mid">Mid level (2–5 years)</option>
            <option value="senior">Senior (5+ years)</option>
          </select>
          <p className="mt-1 text-[11px] text-text-faint">Company boards put roles at your level first.</p>
        </div>
        <div className="flex flex-wrap gap-x-5 gap-y-2 pt-1">
          <label className="flex cursor-pointer items-center gap-2 text-[12px] text-text-secondary">
            <input type="checkbox" checked={remoteOk} onChange={(e) => setRemoteOk(e.target.checked)} className="h-3.5 w-3.5 accent-[var(--color-accent,#6366f1)]" />
            Open to remote
          </label>
          <label className="flex cursor-pointer items-center gap-2 text-[12px] text-text-secondary">
            <input type="checkbox" checked={internships} onChange={(e) => setInternships(e.target.checked)} className="h-3.5 w-3.5 accent-[var(--color-accent,#6366f1)]" />
            Include internships
          </label>
        </div>
      </div>

      <div className="flex items-center gap-3">
        <Button type="submit" size="sm" loading={save.isPending}>Save preferences</Button>
        <span role="status" className={cn("flex items-center gap-1 text-[11px] transition-opacity", saved ? "text-green opacity-100" : "opacity-0")}>
          <Check className="h-3 w-3" /> Saved
        </span>
        {save.isError && <span className="text-[11px] text-coral">Could not save. Try again.</span>}
      </div>
    </form>
  )
}
