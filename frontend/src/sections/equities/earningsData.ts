import { getJson } from '../../charts/data/adapters.ts'
import { postJson } from '../../lib/http.ts'

export const timing = { before_market: 'Before market', after_market: 'After market' }
type Session = keyof typeof timing
export type Upcoming = {
  status: 'confirmed'; date: string; source: string; session?: Session | null
} | { status: 'projected'; start: string; end: string }
export type Release = {
  period_end: string; fiscal_year: number; quarter: number
  date?: string; evidence?: string; session?: Session | null
  source?: string | null; timing_source?: string; filing: string | null; filed: string
  values_available_on?: string | null
  earnings_filing?: string | null; earnings_filed?: string
  eps: number | null; revenue: number | null; derived_eps: boolean
  eps_yoy: number | null; eps_qoq: number | null; revenue_yoy: number | null; revenue_qoq: number | null
  analysis?: {
    before: string; first: string; expected: ExpectedMove | null; stock: Returns | null
    benchmarks: Record<string, Returns | null>
    volatility: { before: IvPoint | null; after: IvPoint | null; change: number | null }
  } | null
}
export type IvPoint = { date: string; iv: number; iv_percentile: number | null; iv_rank: number | null; rank_count: number }
export type ExpectedMove = { percent: number; expiry: string; strike: number; snapshot: string }
export const horizons = ['1', '3', '5', '10', '20'] as const
export type Returns = Record<typeof horizons[number] | 'previous', number | null> & { provider: string }
type Listing = {
  id: string; symbol: string; name: string; sector: string | null; currency: string
  market_cap: number | null; market_cap_as_of: string | null
}
export type CalendarData = { upcoming: Array<Listing & Upcoming>; recent: Array<Listing & Release>; today: string; companies: number }
export type EarningsData = {
  id: string; symbol: string; name: string; currency: string; upcoming: Upcoming | null; rows: Release[]
  benchmarks?: string[]; summary: { n: number; average_absolute?: number | null; median?: number }
  expected: ExpectedMove | null; price_status?: string
}
const endpoint = (params: Record<string, string>) =>
  `${import.meta.env.BASE_URL}api/equities/earnings?${new URLSearchParams(params)}`

export const loadEarningsCalendar = (from: string, to: string, signal: AbortSignal) =>
  getJson<CalendarData>(endpoint({ from, to }), signal)
export const loadCompanyEarnings = (id: string, signal?: AbortSignal) =>
  getJson<EarningsData>(endpoint({ id }), signal)
export const refreshCompanyEarnings = (id: string, periodEnd: string) =>
  postJson<EarningsData>('/api/equities/earnings/refresh', { id, periodEnd })
export const upcomingLabel = (event: Upcoming) =>
  event.status === 'confirmed' ? event.date : `${event.start} – ${event.end}`
