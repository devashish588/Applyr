export interface ApiResponse<T = unknown> {
  success?: boolean
  error?: string
  [key: string]: unknown
  data?: T
}

export interface AuthUser {
  id: number
  email: string
  name: string | null
  llm_provider: string | null
  /** False for an account that signs in with Google. */
  has_password?: boolean
}

export interface AuthStatus {
  authenticated: boolean
  /** False on a local install that runs without sign-in. */
  login_required?: boolean
  /** Whether this server has Google sign-in set up. */
  google?: boolean
  user?: AuthUser
}

/** Where a job was found, from its first saved source record. */
export interface FoundOn {
  name: string
  through_search: boolean
  url: string | null
  first_seen: string | null
  others: number
}

export interface Job {
  /** Set when this person hid it. */
  hidden_at?: string | null
  id: number
  title: string | null
  company: string | null
  url: string | null
  source: string | null
  location: string | null
  type: string | null
  hr_email: string | null
  jd_text: string | null
  fit_score: number | null
  status: string | null
  scraped_at: string | null
  posted_at?: string | null
  applied_at: string | null
  cover_letter_path: string | null
  tailored_resume_path: string | null
  email_subject: string | null
  email_body: string | null
  match_details_json: string | null
  needs_review: number | null
  required_skills?: string[]
  canonical_id?: string | null
  last_seen_at?: string | null
  source_url_canonical?: string | null
  source_reliability?: string | null
  is_duplicate_of?: string | null
  is_duplicate?: boolean | null
  canonical_job_id?: string | null
  freshness_state?: string | null
  // Real-job check (migration 028): 0-100 score, plain-language reasons, liveness
  real_score?: number | null
  real_reasons?: string[]
  closed_at?: string | null
  last_checked_at?: string | null
  /** Rule-based reasons the job doesn't suit you (migration 029); empty = passes. */
  fit_flags?: string[]
  found_on?: FoundOn | null
}

export interface MatchDetails {
  final_score: number
  recommendation: string
  explanation: string
  why_this_score?: string
  skill_match?: MatchComponent
  experience_match?: MatchComponent
  role_match?: MatchComponent
  location_match?: MatchComponent
  seniority_match?: MatchComponent
  matched_skills?: string[]
  missing_skills?: string[]
  matched_requirements?: string[]
  missing_requirements?: string[]
  skills_to_highlight?: string[]
}

export interface MatchComponent {
  score: number
  max_score: number
  weight: number
  weighted_score: number
  label: string
  details: string[]
  matched: string[]
  missing: string[]
}

export interface Recruiter {
  id: number
  company: string | null
  job_id: number | null
  name: string | null
  role: string | null
  department: string | null
  email: string | null
  confidence: number
  source: string | null
  linkedin: string | null
  contact_type: string | null
  rank_score: number
  discovered_at: string | null
}

export interface ResumeStatus {
  uploaded: boolean
  parsed: ResumeParseInfo | false
  path?: string
  filename?: string
  size?: number
  modified?: string
}

export interface ResumeParseInfo {
  name: string
  email: string
  confidence: number
  quality_score: number
  skills_count: number
  experience_count: number
  education_count: number
}

export interface ParsedResume {
  success: boolean
  filename?: string
  file_size?: number
  uploaded_at?: string
  parse_status?: string
  parsed_json?: Record<string, unknown>
  skills_json?: string[] | Record<string, string[]>
  roles_json?: string[] | ScoredRole[]
  error?: string
}

export interface ScoredRole {
  role: string
  score: number
}

export interface Analytics {
  total_jobs: number
  strong_matches: number
  recruiters_found: number
  applications_drafted: number
  applications_submitted: number
  responses: number
  interviews: number
  offers: number
  emails_drafted: number
  emails_sent: number
  avg_score: number
  total_runs: number
  source_distribution: Record<string, number>
  startup_matches: number
  referral_opportunities: number
  followups_due: number
  interviews_scheduled: number
  offers_received: number
  applications_by_source: Record<string, number>
  application_status_breakdown: Record<string, number>
  interview_conversion_rate: number
  company_response_rate: number
  /** The last eight weeks, oldest first; the last one ends today. */
  weekly_activity?: { from: string; to: string; applications: number; responses: number }[]
  dry_run: boolean
}

export interface SystemStatus {
  status: string
  timestamp: string
  resume_uploaded: boolean
  resume_parsed: boolean
  resume_path: string | null
  recruiters_count: number
  env_keys: Record<string, boolean>
  email: {
    configured: boolean
    from_email: string | null
    provider: string | null
    gmail_status?: string
    health?: string
  }
  recruiter_discovery: {
    apollo?: boolean
    hunter: boolean
    clearbit: boolean
    active: boolean
  }
}

export interface EmailStatus {
  success: boolean
  configured: boolean
  provider: string | null
  from_email: string | null
  resend_configured: boolean
  gmail: {
    configured: boolean
    account: string | null
    status: string
    has_credentials: boolean
    has_token: boolean
    token_expired: boolean
  }
}

export interface PipelineConfig {
  dry_run: boolean
  auto_apply: boolean
  min_fit_score: number
  max_emails_per_run: number
  max_per_day: number
  scheduler_enabled: boolean
  scheduler_cron: string
}

export interface PipelineEvent {
  /** Its place in the saved log; steps made up on this device have none. */
  id?: number
  step: string
  msg: string
  pct: number
  agent: string
  status: string
  timestamp?: string
  count?: number
  results?: Record<string, unknown>
  error?: string
  blocked?: boolean
  validation?: Record<string, unknown>
  duration_ms?: number
  /** Rebuilt from the database after the live stream was gone. */
  replay?: boolean
}

export interface SetupStep {
  id: string
  label: string
  ok: boolean
  message: string
}

export interface SetupStatus {
  success: boolean
  steps: SetupStep[]
  completed: number
  total: number
  percent: number
  ready: boolean
}

export interface EmailDraft {
  id: number
  title: string | null
  company: string | null
  hr_email: string | null
  email_subject: string | null
  email_body: string | null
  status: string | null
  fit_score: number | null
}

export interface Profile {
  personal: {
    name: string
    email: string
    phone: string
    linkedin: string
    github: string
    portfolio: string
    city: string
    pincode: string
  }
  skills: Record<string, string[]>
  job_preferences: {
    target_roles: string[]
    target_locations: string[]
    min_salary: number
    remote_ok: boolean
    fulltime_only: boolean
    experience_level?: "entry" | "mid" | "senior"
    interested_industries: string[]
  }
  experience_summary: string
  key_achievements: string[]
  inferred_roles?: string[]
}

export interface RunLog {
  id: number
  run_id: string
  triggered_by: string | null
  started_at: string | null
  finished_at: string | null
  jobs_found: number
  jobs_filtered: number
  jobs_applied: number
  emails_sent: number
  errors_count: number
  status: string
  summary_json: string | null
}

export interface CopilotRequest {
  message: string
  history?: { role: string; content: string }[]
  job_id?: number
}

export interface CopilotResponse {
  success: boolean
  message: string
  suggestions?: string[]
  action_type?: string
  error?: string
  /** True when the AI was unreachable and this is a canned tip, not an answer. */
  offline?: boolean
  /** The Copilot does no lookup: "job_post" when it was given the posting, else "general" AI knowledge. */
  grounding?: "job_post" | "general"
  /** Pay figures, numbers or tech names in the answer that the job post doesn't contain. */
  unsourced?: string[]
}

export interface BehavioralQuestion {
  question: string
  category: string
  star_guidance: string
}

export interface TechnicalQuestion {
  question: string
  topic: string
  expected_answer_outline: string
}

export interface InterviewPrepKit {
  behavioral_questions: BehavioralQuestion[]
  technical_questions: TechnicalQuestion[]
  talking_points: string[]
  company_insights: string
  /** Insights kept because their quote is in the job post; the AI did no other research. */
  company_insights_quotes?: { claim: string; quote: string }[]
  /** How many AI insights were dropped for not quoting the job post. */
  company_insights_dropped?: number
  company_insights_source?: "job_post" | "none"
  /** true when the AI was unavailable and this is a generic backup kit */
  offline?: boolean
}

export interface InterviewPrepResponse {
  success: boolean
  prep: InterviewPrepKit
  error?: string
}

export interface InterviewEvaluation {
  /** null when the AI was unavailable and the answer wasn't scored */
  score: number | null
  offline?: boolean
  feedback: string
  strengths: string[]
  areas_for_improvement: string[]
  sample_improved_answer: string
}

export interface InterviewEvalResponse {
  success: boolean
  evaluation: InterviewEvaluation
  error?: string
}

