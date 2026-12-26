import type { Upcoming } from './earningsData.ts'
import type { PositioningMetrics } from './ownershipData.ts'
import { cachedJson } from '../../lib/http.ts'

export const periods = ['1D', '1W', '1M', '3M', 'YTD', '1Y'] as const
export type ReturnPeriod = typeof periods[number]

export type VolatilityPoint = {
  date: string
  iv: number
  open: number
  high: number
  low: number
  iv_high: number
  iv_low: number
  iv_percentile: number | null
  iv_rank: number | null
  percentile_count: number
  rank_count: number
  rv20: number | null
  rv30: number | null
  rv20_count: number
  rv30_count: number
  iv_rv: number | null
  vrp: number | null
  change_1d: number | null
  change_5d: number | null
  change_20d: number | null
}

export type VolatilitySummary = VolatilityPoint & {
  first: string
  observations: number
  percentile_days: number
  rank_days: number
}
export type VolatilityRow = MarketRow & {
  category: string
  enabled: boolean
  collection?: { status: string; reason?: string } | null
}
export type VolatilityData = {
  instruments: VolatilityRow[]
  history: Record<string, VolatilityPoint[]>
  expected: string
}

const volatilityRead = cachedJson({ ttlMs: 0, maxEntries: 0 })

export function loadVolatility(ids: string[] = [], percentile = 252, rank = 252, signal?: AbortSignal) {
  const params = new URLSearchParams({ percentile: String(percentile), rank: String(rank) })
  if (ids.length) params.set('ids', ids.join(','))
  return volatilityRead<VolatilityData>(`/api/equities/volatility?${params}`, signal)
}

export type MarketRow = {
  id: string
  symbol: string
  venue?: string
  name: string
  kind: 'stock' | 'etf' | 'index'
  currency: string
  sector: string | null
  industry: string | null
  research: boolean
  sp500: boolean
  volatility?: VolatilitySummary | null
  upcoming_earnings?: Upcoming | null
  positioning?: PositioningMetrics
  price?: number
  volume?: number | null
  date?: string
  provider?: 'ibkr' | 'fmp' | 'yahoo'
  returns?: Partial<Record<ReturnPeriod, number>>
  high_distance?: number
  low_distance?: number
  fundamentals: Record<string, number | string | null>
}

export type MarketData = {
  instruments: MarketRow[]
  history: Record<string, Array<[string, number]>>
  indices: Record<string, string>
  sectors: Record<string, string>
  benchmarks?: string[]
  generated_at?: string
  breadth: {
    expected?: string
    date: string | null
    stocks: number
    priced: number
    comparable: number
    advancing: number | null
    declining: number | null
    unchanged: number | null
    range_coverage: number
    volume_coverage: number
    volume_provider: MarketRow['provider']
    new_highs: number | null
    new_lows: number | null
  }
  movers: Record<'gainers' | 'losers' | 'active', string[]>
}

const marketRead = cachedJson({ ttlMs: 60_000, maxEntries: 1 })

export function loadMarket(signal?: AbortSignal) {
  return marketRead<MarketData>('/api/equities/market', signal)
}

const amount = new Intl.NumberFormat('en-US', { maximumFractionDigits: 2 })
const compact = new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 2 })

export function valueText(value: number | null | undefined, type?: 'percent' | 'compact' | 'level' | 'points' | 'ratio') {
  if (value == null) return '—'
  if (type === 'level') return `${amount.format(value)}%`
  if (type === 'points') return `${value > 0 ? '+' : ''}${amount.format(value)} pp`
  if (type === 'ratio') return `${amount.format(value)}×`
  if (type === 'compact') return compact.format(value)
  if (type === 'percent') return `${value > 0 ? '+' : ''}${amount.format(value)}%`
  return amount.format(value)
}

export function changeColor(value: number | null | undefined) {
  return value == null || value === 0 ? 'text-muted' : value < 0 ? 'text-negative' : 'text-positive'
}
