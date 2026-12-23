import client from "./client"

/** One job on Today's shortlist (see core/services/today_service.py). */
export interface TodayItem {
  job: {
    id: number
    title: string
    company: string
    location?: string | null
    url?: string | null
    posted_at?: string | null
    scraped_at?: string | null
    real_score?: number | null
    source?: string | null
  }
  fit_score?: number | null
  real_reasons: string[]
  priority?: { tier?: string; reason?: string } | null
  is_new: boolean
  /** Plain reasons: skills it names that you have, what you lack, years asked, place, date. */
  why: string[]
}

/** Applied this week and reply rate, in place of an Analytics page. */
export interface TodayNumbers {
  applied_total: number
  applied_this_week: number
  emails_sent_30d: number
  replies_30d: number
  /** Percent of the emails sent in the last 30 days that got a reply; null until one is sent. */
  reply_rate: number | null
}

export interface TodayResult {
  shortlist: TodayItem[]
  /** Real, open, fitting jobs not yet applied to. */
  eligible: number
  new_today: number
  ranked_at?: string
  numbers?: TodayNumbers | null
}

export async function fetchToday(refresh = false): Promise<TodayResult> {
  const { data } = await client.get(`/api/today${refresh ? "?refresh=1" : ""}`, { timeout: 120000 })
  return data
}
