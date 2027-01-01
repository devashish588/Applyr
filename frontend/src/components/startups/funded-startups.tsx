import { useState } from "react"
import { Link } from "react-router-dom"
import { useMutation, useQuery } from "@tanstack/react-query"
import { ExternalLink, Search } from "lucide-react"
import { apiError, getContactSearch } from "@/api/contacts"
import { fetchFunded, findFundedContact, type FundedHours, type FundedRound } from "@/api/funded"
import { ResultView } from "@/components/contacts/contact-finder"
import { Badge } from "@/components/ui/badge"
import { Button } from "@/components/ui/button"
import { LoadError } from "@/components/ui/load-error"
import { cn } from "@/lib/utils"

const WINDOWS: { hours: FundedHours; label: string }[] = [
  { hours: 24, label: "24 hours" }, { hours: 48, label: "48 hours" }, { hours: 168, label: "7 days" },
]

/** Indian startups that just raised money, and their founders to write to. */
export function FundedStartups() {
  const [picked, setPicked] = useState<FundedHours | null>(null)
  const first = useQuery({ queryKey: ["funded", 48], queryFn: () => fetchFunded(48), staleTime: 300000 })
  // News is thin at weekends and on holidays: start with the week when two days have nothing.
  const hours = picked ?? (first.data && !first.data.counts["48"] && first.data.counts["168"] ? 168 : 48)
  const list = useQuery({ queryKey: ["funded", hours], queryFn: () => fetchFunded(hours), staleTime: 300000, enabled: hours !== 48 })
  const { data, isLoading, error, refetch } = hours === 48 ? first : list
  const counts = (data ?? first.data)?.counts

  return (
    <div className="flex-1 overflow-y-auto p-6">
      <div className="mx-auto max-w-3xl space-y-5">
        <div className="flex flex-wrap items-end justify-between gap-3">
          <div>
            <h2 className="text-[15px] font-medium tracking-tight">Just funded in India</h2>
            <p className="text-[12px] text-text-muted">Startups with new money often hire next. From startup news, with a link to each article.</p>
          </div>
          <div role="group" aria-label="Announced in the last" className="flex gap-1">
            {WINDOWS.map((w) => (
              <button key={w.hours} type="button" aria-pressed={hours === w.hours} onClick={() => setPicked(w.hours)}
                className={cn("rounded-lg border px-2.5 py-1.5 text-xs", hours === w.hours
                  ? "border-accent/40 bg-accent/[0.08] text-accent-sub" : "border-border text-text-secondary hover:border-border-hover")}>
                {w.label}{counts ? ` (${counts[String(w.hours)] ?? 0})` : ""}
              </button>
            ))}
          </div>
        </div>
        {isLoading ? (
          <p role="status" className="text-[13px] text-text-secondary">Reading today's startup news…</p>
        ) : error || !data ? (
          <LoadError what="funded startups" onRetry={() => refetch()} />
        ) : data.rounds.length === 0 ? (
          <p className="rounded-xl border border-dashed border-border px-5 py-10 text-center text-[13px] text-text-secondary">
            No funding news in this time. Weekends and holidays are often quiet.
          </p>
        ) : (
          data.rounds.map((r) => <RoundCard key={r.id} r={r} />)
        )}
        {!!data?.not_read.length && <p className="text-[11px] text-text-muted">Couldn't read just now: {data.not_read.join(", ")}.</p>}
      </div>
    </div>
  )
}

function RoundCard({ r }: { r: FundedRound }) {
  const [searchId, setSearchId] = useState(r.search_id)
  const [site, setSite] = useState("")
  const start = useMutation({ mutationFn: (site?: string) => findFundedContact(r.id, site), onSuccess: (s) => setSearchId(s.id) })
  const search = useQuery({
    queryKey: ["contactSearch", searchId],
    queryFn: () => getContactSearch(searchId as string),
    enabled: !!searchId,
    refetchInterval: (q) => (q.state.data?.status === "running" || !q.state.data ? 1500 : false),
  }).data
  const running = start.isPending || (!!searchId && (!search || search.status === "running"))
  const facts = [r.round, r.sector, r.city].filter(Boolean).join(" · ")

  return (
    <article className="space-y-3 rounded-xl border border-border bg-bg-secondary p-5">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <div className="min-w-0">
          <h3 className="text-sm font-semibold text-text-primary">{r.company}</h3>
          {facts && <p className="text-xs text-text-muted">{facts}</p>}
        </div>
        <Badge variant={r.amount ? "green" : "neutral"}>{r.amount ?? "Amount not stated"}</Badge>
      </div>
      <dl className="space-y-1 text-xs text-text-secondary">
        {r.founders.length > 0 && <div><dt className="inline text-text-muted">Founders: </dt><dd className="inline">{r.founders.join(", ")}</dd></div>}
        {r.investors && <div><dt className="inline text-text-muted">Investors: </dt><dd className="inline">{r.investors}</dd></div>}
      </dl>
      {r.roles.length > 0 && (
        <ul className="space-y-1 text-xs">
          {r.roles.map((j) => (
            <li key={j.id}>
              <Link to={`/jobs/${j.id}`} className="text-accent hover:underline">{j.title}</Link>
              <span className="text-text-muted">{j.location ? ` · ${j.location}` : ""}{j.fits ? " · fits you" : ""}</span>
            </li>
          ))}
        </ul>
      )}
      <p className="flex flex-wrap gap-x-3 gap-y-1 text-[11px] text-text-muted">
        {new Date(r.announced_at).toLocaleDateString(undefined, { day: "numeric", month: "short" })}
        {r.sources.map((s) => (
          <a key={s.url} href={s.url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-accent hover:underline">
            {s.name} <ExternalLink className="h-3 w-3" aria-hidden />
          </a>
        ))}
      </p>
      {running ? (
        <p role="status" className="text-xs text-text-secondary">{search?.progress || "Starting"}… (usually under a minute)</p>
      ) : search?.status === "done" && search.result ? (
        <div className="space-y-4 border-t border-border pt-4">
          <ResultView r={search.result} />
          {!search.result.domain && (
            <form className="flex gap-2" onSubmit={(e) => { e.preventDefault(); if (site.trim()) start.mutate(site.trim()) }}>
              <label htmlFor={`site-${r.id}`} className="sr-only">{r.company}'s website</label>
              <input id={`site-${r.id}`} value={site} onChange={(e) => setSite(e.target.value)} placeholder="Company website, e.g. acme.com"
                className="h-8 min-w-0 flex-1 rounded-lg border border-border bg-white/[0.02] px-2.5 text-xs text-text-primary outline-none placeholder:text-text-faint focus:border-accent/60" />
              <Button size="sm" type="submit" disabled={!site.trim()}>Search</Button>
            </form>
          )}
        </div>
      ) : (
        <Button size="sm" className="gap-1.5" onClick={() => start.mutate(undefined)}><Search className="h-3.5 w-3.5" aria-hidden /> Find the founder's contact</Button>
      )}
      {(start.isError || search?.status === "failed") && (
        <p role="alert" className="text-xs text-coral">{search?.error || apiError(start.error, "Couldn't start the search.")}</p>
      )}
    </article>
  )
}
