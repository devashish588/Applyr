import { Compass } from "lucide-react"
import { Topbar } from "@/components/layout/topbar"
import { PageTabs, usePageTab } from "@/components/layout/page-tabs"
import DiscoverJobsPage from "./discover-jobs"
import PipelinePage from "./pipeline"

const TABS = [
  { key: "jobs", label: "Jobs" },
  { key: "almost", label: "Almost fits" },
  { key: "sources", label: "Sources and runs" },
]

/** Jobs (PRD R11): the job list, with Sources and runs merged in as a tab. */
export default function JobsPage() {
  const tab = usePageTab(TABS)
  return (
    <>
      <Topbar title="Jobs" icon={<Compass className="h-4 w-4" />} />
      <PageTabs tabs={TABS} label="Jobs sections" />
      {tab === "sources" ? <PipelinePage embedded /> : <DiscoverJobsPage key={tab} embedded almost={tab === "almost"} />}
    </>
  )
}
