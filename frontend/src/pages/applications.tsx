import { Briefcase } from "lucide-react"
import { Topbar } from "@/components/layout/topbar"
import { PageTabs, usePageTab } from "@/components/layout/page-tabs"
import { ApplicationsBoard } from "@/components/applications/applications-board"
import InboxPage from "./inbox"
import InterviewPage from "./interview"

const TABS = [
  { key: "board", label: "Board" },
  { key: "drafts", label: "Drafts and replies" },
  { key: "interview", label: "Interview prep" },
]

/** Applications (PRD R11): the board, with Drafts and replies and Interview prep merged in as tabs. */
export default function ApplicationsPage() {
  const tab = usePageTab(TABS)
  return (
    <>
      <Topbar title="Applications" icon={<Briefcase className="h-4 w-4" />} />
      <PageTabs tabs={TABS} label="Applications sections" />
      {tab === "drafts" ? <InboxPage embedded /> : tab === "interview" ? <InterviewPage embedded /> : <ApplicationsBoard />}
    </>
  )
}
