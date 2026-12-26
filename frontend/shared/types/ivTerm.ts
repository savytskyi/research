// /api/options/iv-term-structure (options/analytics/iv_term.py via options/api.py). IV values are annualized percent
// (40 = 40%); changes and spreads are vol points.

export type IvTermQuality = 'good' | 'degraded' | 'invalid'

export type IvTermQuote = {
  strike: number; right: 'C' | 'P'; bid: number | null; ask: number | null; mid: number | null; relative_spread: number | null
  market_data_type: number | null; quote_at: string | null; age_seconds: number | null; ibkr_iv: number | null; ibkr_iv_source: string | null
}

export type IvTermChange = {
  same_expiry: number | null; previous_same_expiry: number | null
  same_maturity: number | null; previous_same_maturity: number | null
}

export type IvTermPoint = {
  expiry_id: number; trading_class: string; expiry: string; kind: 'monthly' | 'weekly'; weekday: string | null
  future: string; future_con_id: number; future_expiry: string | null
  status: string; quality: IvTermQuality; flags: string[]; atm_iv: number | null; atm_method?: string | null
  implied_move?: number | null
  straddle_move?: { move: number; strike: number; distance_pct: number; flags: string[] } | null
  as_of?: string; expires_at?: string; years?: number; dte?: number; capture_start?: string; capture_end?: string
  future_price?: number | null; future_price_source?: string | null; future_quote_at?: string | null; underlying_move_pct?: number | null
  rate?: number; rate_source?: string; rate_fallback?: boolean
  strikes?: { below: number | null; above: number | null }
  quotes?: IvTermQuote[]; quote_exclusions?: Record<string, number>; quotes_accepted?: number
  ibkr_atm_iv?: number | null; ibkr_difference?: number | null
  changes?: Record<string, IvTermChange>
}

export type IvTermLeg = { expiry: string; trading_class: string; future: string; dte: number; atm_iv: number; quality: IvTermQuality }
export type IvTermConstantMaturity = { days: number; value: number | null; status: string; legs: IvTermLeg[]; flags: string[] }

export type IvTermRun = {
  run_id: number; trading_date: string; started_at: string; finished_at: string | null; status: string
  expiries: number; weekly_expiries: number; coverage: 'full_chain' | 'monthly_only'
  first_capture: string | null; last_capture: string | null; daily?: boolean
}

export type IvTermCurve = IvTermRun & {
  key: string; label: string; status: 'ok'
  requested: { kind: string; sessions?: number; trading_date?: string; run_id?: number } | null
  points: IvTermPoint[]; valid_points: number; as_of_start: string | null; as_of_end: string | null
  constant_maturity: Record<string, IvTermConstantMaturity>
}

export type IvTermMissing = {
  key: string; label: string; status: 'missing'; reason: string
  requested: { kind: string; sessions?: number; trading_date?: string; run_id?: number; reason?: string }
  nearest_earlier: { trading_date: string; run_id: number } | null
}

export type IvTermComparison = IvTermCurve | IvTermMissing

export type IvTermTenor = {
  days: number; value: number | null; status: string; legs: IvTermLeg[]; flags: string[]
  previous_day: number | null; previous_week: number | null; change_day: number | null; change_week: number | null
}

export type IvTermPercentile = {
  status: string; observations: number; required: number; current: number | null; percentile: number | null; rank: number | null
  start: string | null; end: string; min: number | null; max: number | null
}

export type IvTermOvx = { date: string; value: number; same_date: boolean }

export type IvTermResponse = {
  status: 'ok'; symbol: string; method_version: string; note: string
  latest: IvTermCurve
  comparisons: IvTermComparison[]
  summary: {
    tenors: IvTermTenor[]
    spreads: Array<{ id: string; short: number; long: number; value: number | null; previous_day: number | null; previous_week: number | null }>
    short_term_change_day: { days: number | null; value: number | null }
    thirty_day_change_week: { days: number; value: number | null }
    shape: IvTermShape
  }
  summary_basis: { previous_day: { run_id: number; trading_date: string } | null; previous_week: { run_id: number; trading_date: string } | null }
  percentiles: Record<string, IvTermPercentile>
  history: Array<{ trading_date: string; run_id: number; coverage: string; cm: Record<string, number | null> }>
  ovx: { latest: IvTermOvx | null; comparisons: Record<string, IvTermOvx | null> } | null
  ovx_status: { status: string; date?: string; value?: number; source?: string; detail?: string }
  runs: IvTermRun[]
  settings: Record<string, unknown> & { tenors: number[]; percentile_min_observations: number; near_expiry_days: number }
} | { status: 'no_data'; symbol: string; method_version: string; runs: []; curves: [] }

/** Curve shape from constant-maturity IV (options/analytics/iv_term.shape). `excess` is the middle tenor's distance
 *  from the nearer endpoint for humped/dipped curves. */
export interface IvTermShape {
  status: string
  shape: 'upward' | 'flat' | 'inverted' | 'humped' | 'dipped' | null
  short: number | null
  long: number | null
  slope: number | null
  threshold?: number
  peak?: number | null
  trough?: number | null
  excess?: number | null
}
