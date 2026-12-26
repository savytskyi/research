// Manual CL/MCL options portfolio (options/portfolio.py). Every number is computed in Python.

export type PortfolioSource = 'latest' | 'live'

export type PortfolioExposure = {
  raw_delta: number | null
  barrel_delta: number | null
  cl_delta: number | null
  barrel_gamma: number | null
  cl_gamma: number | null
  theta_usd: number | null
  vega_usd: number | null
}

export type PortfolioTotalKey = Exclude<keyof PortfolioExposure, 'raw_delta'>

export type PortfolioTotals = Record<PortfolioTotalKey, number | null> & {
  missing: Record<PortfolioTotalKey, number>
  positions: number
}

export type PortfolioPosition = {
  id: number
  instrument_type: 'FUTURE' | 'OPTION'
  underlying: 'CL' | 'MCL'
  future_con_id: number
  option_con_id: number | null
  quantity: number
  broker: string | null
  note: string | null
  created_at: string
  updated_at: string
  right: 'C' | 'P' | null
  strike: number | null
  trading_class: string | null
  option_expiry: string | null
  future_expiry: string
  local_symbol: string
  multiplier: number | null
  expired: boolean
  expires_today: boolean
  warnings: string[]
  future_code: string
  label: string
  detail: string
  same_contract: { rows: number; net_quantity: number } | null
  values: {
    price: number | null
    price_source?: string | null
    bid?: number | null
    ask?: number | null
    last?: number | null
    iv: number | null
    underlying_price: number | null
    delta: number | null
    gamma: number | null
    theta: number | null
    vega: number | null
    greek_source?: string | null
  }
  data: {
    source: 'live' | 'snapshot' | 'none' | 'exact'
    fallback: boolean
    captured_at: string | null
    price_from?: 'live' | 'snapshot' | null
    fallback_reason?: string
    run_id?: number
  }
  missing: string[]
  status: 'ok' | 'partial' | 'no_data' | 'expired' | 'unverified_expiration' | 'unsupported_exposure_units'
  exposure: PortfolioExposure
}

export type PortfolioQuality = {
  source: PortfolioSource
  positions: number
  active: number
  expired: number
  futures: number
  options: number
  live: number
  snapshot: number
  fallback: number
  no_data: number
  partial: number
  snapshot_times: string[]
  mixed_snapshot_times: boolean
  oldest: string | null
  newest: string | null
  live_at: string | null
}

export type PortfolioLiveRefresh = {
  status: 'ok' | 'partial' | 'failed' | 'empty'
  requested: number
  options: number
  futures: number
  received_greeks: number
  errors: Array<{ con_id: number; code?: number | null; message: string }>
  refreshed_at: string | null
  error?: string
}

export type PortfolioBreakdownRow = PortfolioTotals & { key: string }
export type PortfolioFutureRow = PortfolioTotals & {
  future_con_id: number
  future_code: string
  underlying: string
  future_expiry: string
  expired: boolean
}

export type PortfolioResponse = {
  source: PortfolioSource
  as_of: string
  today: string
  cl_equivalent_barrels: number
  positions: PortfolioPosition[]
  totals: PortfolioTotals
  breakdown: { by_kind: PortfolioBreakdownRow[]; by_future: PortfolioFutureRow[] }
  quality: PortfolioQuality
  units: Record<string, string>
  changed_id?: number
  live_refresh?: PortfolioLiveRefresh
}

export type PortfolioFuture = {
  con_id: number
  symbol: string
  local_symbol: string
  contract_month: string
  expiry: string
  multiplier: number | null
  option_expiries: number
  code: string
}

export type PortfolioExpiry = { id: number; trading_class: string; expiry: string; multiplier: number | null; contracts: number }
export type PortfolioStrike = { con_id: number; local_symbol: string; strike: number; delta: number | null }
