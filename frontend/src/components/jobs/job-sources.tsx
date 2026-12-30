import { useQuery } from "@tanstack/react-query"
import { fetchJobSourcesForJob } from "@/api/job_sources"
import { shortDate } from "@/lib/utils"

/** Every place a job was seen, with a link to each. */
export function JobSources({ jobId }: { jobId: number }) {
  const { data } = useQuery({ queryKey: ["job-sources", jobId], queryFn: () => fetchJobSourcesForJob(jobId) })
  if (!data?.sources.length) return null
  const best = data.primary?.best_application_url
  return (
    <>
    <ul className="space-y-1">
      {data.sources.map((s) => (
        <li key={`${s.source_id} ${s.url}`} className="flex items-center justify-between gap-2 rounded border border-border/30 bg-white/[0.01] px-2 py-1 text-[11px] text-text-muted">
          <span className="truncate">
            {s.label}{s.through_search && " through web search"}{s.first_seen && ` · ${shortDate(s.first_seen)}`}
          </span>
          {/^https?:\/\//i.test(s.url) && (
            <a href={s.url} target="_blank" rel="noopener noreferrer" className="shrink-0 text-[10px] text-accent-sub">Open</a>
          )}
        </li>
      ))}
    </ul>
    {best && best !== data.primary?.url && /^https?:\/\//i.test(best) && (
      <div className="mt-3 rounded border border-emerald-500/20 bg-emerald-500/10 p-2 text-[11px]">
        <div className="font-medium text-emerald-400">Best place to apply</div>
        <a href={best} target="_blank" rel="noopener noreferrer" className="break-all text-accent-sub">{best}</a>
      </div>
    )}
    </>
  )
}
