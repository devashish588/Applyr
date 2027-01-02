import { Link } from "react-router-dom"
import { PlainPage } from "@/components/layout/plain-page"

const PARTS: [string, string[]][] = [
  ["What Applyr keeps", [
    "Your name, email address, resume, job preferences, applications, notes, letters, and the emails you write here.",
    "Work addresses of people at companies, found on public pages, while you look for someone to write to. They are deleted after a while; emails you sent stay.",
    "Passwords are kept only as a scrambled code. Your AI keys are kept encrypted.",
  ]],
  ["Who can see it", [
    "Other people using this Applyr can't see your resume, letters, applications, emails or jobs you paste. Jobs found on job sites are shared by everyone.",
    "Whoever runs this Applyr looks after its database, so they could look at what is in it.",
  ]],
  ["Where it goes", [
    "AI company: your resume's text and the job post are sent to the AI service whose key is used, to score jobs and write letters.",
    "Search service: company names, job titles and names of people at companies are searched for, not your resume.",
    "Gmail, only if you connect it: Applyr sends the emails you press Send on. If you allow reply tracking, it reads who wrote, to whom, the subject and the date, never the message.",
    "Applyr sells nothing and shows no ads.",
  ]],
  ["Your choices", [
    "In Settings you can download everything or delete your account. Deleting is immediate and can't be undone. The database company may hold backups for a short time after.",
    "Applyr uses one cookie, to keep you signed in.",
  ]],
]

export default function PrivacyPage() {
  return (
    <PlainPage>
      <h1 className="text-[24px] font-semibold leading-tight tracking-tight">Your data in Applyr</h1>
      {PARTS.map(([title, lines]) => (
        <section key={title} className="space-y-2">
          <h2 className="text-[15px] font-medium">{title}</h2>
          <ul className="list-disc space-y-1.5 pl-4 text-[14px] text-text-secondary">{lines.map((l) => <li key={l}>{l}</li>)}</ul>
        </section>
      ))}
      <p className="text-[13px] text-text-secondary">Got an email from someone using Applyr? <Link to="/opt-out" className="text-accent-sub hover:underline">Ask to be left out</Link>.</p>
      <Link to="/" className="text-[13px] text-accent-sub hover:underline">Back to Applyr</Link>
    </PlainPage>
  )
}
