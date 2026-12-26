import { fetchApi, postJson } from '../../lib/http.ts'
import { getJson } from '../../charts/data/adapters.ts'
import type { OhlcvDataset } from '@savytskyi/charts/core/types'

export const kinds = { stock: 'Stock', etf: 'ETF', index: 'Index' }
export const providers = { ibkr: 'Interactive Brokers', fmp: 'Financial Modeling Prep', yahoo: 'Yahoo Finance' }
export const bases = { split_adjusted: 'Split-adjusted', unadjusted: 'Unadjusted', index_level: 'Index level' }
export const sessions = { regular: 'Provider regular session', publisher: 'Publisher session' }

export type Listing = {
  id: string
  symbol: string
  name: string
  kind: keyof typeof kinds
  venue: string
  currency: string
  timezone: string
  research?: boolean
  references: Partial<Record<keyof typeof providers, { value: string; exchange: string | null; valid_from: string | null }>>
}
export type Interval = '1d' | '1m'
export type EquitySeries = {
  key: string
  provider: keyof typeof providers
  reference: string
  interval: Interval
  basis: keyof typeof bases
  session: keyof typeof sessions
  first_date: string
  last_date: string
  bar_count?: number
  last_collected_at?: string | null
}
export type EquityBar = {
  time: number
  date: string
  open: number
  high: number
  low: number
  close: number
  volume: number | null
  adjusted_close: number | null
  observed_at: string
  origin?: string
}
export type Policy = {
  instrument_id: string; enabled: boolean; intervals: Interval[]; priority: number
  stream_quotes: boolean; stream_minutes: boolean
}
export type Backfill = {
  instrument_id: string; provider: string; interval: Interval; requested_from: string | null
  end_date: string; cursor_date: string; floor_date: string | null; status: string; error: string | null
}
type Evidence = { status: string; reason?: string; checked_at?: string }
export type Operations = {
  next_collection: string | null
  settings: Array<Policy & { symbol: string }>
  jobs: Backfill[]
  providers: Record<string, Evidence>
  provider_attempts: Record<string, Record<string, Evidence>>
  cooldowns: Record<string, number>
  fmp_probe: Record<string, Evidence>
}
export type Overview = LiveData & {
  instrument: Listing; series: EquitySeries[]; selected: EquitySeries | null; bars: EquityBar[]
  collection: Policy; jobs: Backfill[]
  price_status?: 'needs refresh' | 'updated' | 'current' | 'deferred' | 'recently checked' | 'unavailable'
  benchmark_closes?: Array<[string, number]>
  gaps: Array<{ provider: string; interval: Interval; missing: number; sessions: number; first: string; last: string }>
  gap_dates?: Array<{ provider: string; interval: Interval; date: string; missing: number }>
}
export type LiveData = {
  stream: { status: string; feed: string; session: string; error: string | null; checked_at: string } | null
  quote: { received_at: string; trade_at: string | null; feed: string; bid: number | null; ask: number | null
    last: number | null; age_seconds: number; stale: boolean } | null
}

const api = (resource: string, query: Record<string, string>) =>
  `/api/equities/${resource}?${new URLSearchParams(query)}`

export const searchInstruments = (q: string, kind: string, page: number, research = false, signal?: AbortSignal) =>
  getJson<{ instruments: Listing[]; total: number; page: number; page_size: number }>(
    api('instruments', { q, kind, page: String(page), ...(research ? { coverage: 'research' } : {}) }), signal
  )

export const loadOverview = (id: string, interval: Interval, series: string, days: string, signal?: AbortSignal) =>
  getJson<Overview>(api('instrument', { id, interval, series, days }), signal)

export const refreshOverview = (id: string, interval: Interval, series: string, days: string, signal: AbortSignal) =>
  postJson<Overview>('/api/equities/instrument/refresh', { id, interval, series, days }, { signal })

export const loadLive = (id: string, signal?: AbortSignal) => getJson<LiveData>(api('live', { id }), signal)

export const loadCollection = (signal?: AbortSignal) => getJson<Operations>(api('collection', {}), signal)

type CollectionUpdate = { status?: string; error?: string; reason?: string; counts?: Record<string, number> }

export async function requestCollectionUpdate(action: Record<string, unknown>) {
  const response = await fetchApi('/api/equities/manage', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(action)
  })
  return { ok: response.ok, result: await response.json() as CollectionUpdate }
}

export async function manageCollection(action: Record<string, unknown>) {
  const { ok, result } = await requestCollectionUpdate(action)
  if (!ok) throw new Error(result.error ?? 'Collection update failed')
}

export function seriesLabel(series: EquitySeries) {
  return `${providers[series.provider]} · ${bases[series.basis]} · ${sessions[series.session]}`
}

export function toChart(instrument: Listing, series: EquitySeries, bars: EquityBar[]): OhlcvDataset {
  const daily = series.interval === '1d'
  return {
    kind: 'ohlcv',
    meta: {
      id: `equities:${instrument.id}:${series.interval}:${series.key}`,
      title: instrument.symbol,
      source: providers[series.provider],
      unit: instrument.kind === 'index' ? 'points' : instrument.currency,
      frequency: daily ? 'daily' : 'intraday',
      calendar: 'trading',
      timeBasis: daily ? 'period' : 'instant',
      timezone: instrument.timezone
    },
    time: bars.map(row => row.time),
    open: bars.map(row => row.open),
    high: bars.map(row => row.high),
    low: bars.map(row => row.low),
    close: bars.map(row => row.close),
    volume: bars.some(row => row.volume !== null) ? bars.map(row => row.volume) : null
  }
}

export type ResearchPeriod = {
  frequency: 'annual' | 'quarterly'; fiscal_year: number; quarter: number | null
  start: string; end: string; filed: string; accession: string; form: string
  available_on?: string | null; estimated_eps?: boolean; announced?: string | null; earnings_accession?: string | null
  metrics: Record<string, number | string | null>
  filing_valuation?: ValuationPoint
}

/** One daily close valued with the statements public by then. */
export type ValuationPoint = {
  date?: string; period_end?: string; statement_available_on?: string
  price?: number | null; market_cap?: number | null; pe?: number | null; ps?: number | null; pb?: number | null
  ev_ebitda?: number | null; fcf_yield?: number | null; dividend_yield?: number | null
  /** Why the whole valuation is missing, or why single values are. */
  reason?: string | null; reasons?: Record<string, string>
}
export type ValuationHistory = { reason?: string | null; currency?: string | null; price_source?: string | null; points: ValuationPoint[] }

export type CorporateAction = {
  date: string; kind: 'dividend' | 'split'; source: string
  amount?: number; description?: string; declared?: string; record?: string; ex_date?: string
  ratio?: string; date_basis?: string
}

export type CompanyResearch = {
  profile: {
    cik: string; name: string; sector: string | null; industry: string | null; country: string | null; description: string | null
    exchange: string | null; investor_relations: string | null; dividend_source: string | null; currency: string; symbol: string
  } | null
  annual: ResearchPeriod[]; quarterly: ResearchPeriod[]; actions: CorporateAction[]
  current: Record<string, number | string | null>
  upcoming?: { status: 'confirmed'; date: string; source: string } | { status: 'projected'; start: string; end: string } | null
  collected_at?: string
  price_refresh_needed?: boolean
}

export const loadResearch = (id: string, signal?: AbortSignal) => getJson<CompanyResearch>(api('research', { id }), signal)

export const loadValuationHistory = (id: string, signal?: AbortSignal) =>
  getJson<ValuationHistory>(api('valuation-history', { id }), signal)

export type PeerChoice = { id: string; symbol: string; name: string }
export type Peer = PeerChoice & {
  periods: Record<string, { end: string; metrics: Record<string, number> }>
  valuation: Record<string, number | string>
}
export type Distribution = { n: number; median: number; p25: number; p75: number; min: number; max: number }
export type PeerGroup = {
  covered: number; companies: number
  annual: Record<string, Record<string, Distribution>>
  valuation: Record<string, Distribution>
}
export type PeerComparison = {
  target: Peer | null; rows: Peer[]; years: string[]; suggested: string[]; options: PeerChoice[]
  groups: Record<'industry' | 'sector' | 'market', PeerGroup>
  industry: string | null; sector: string | null; currency: string
}

export const loadPeers = (id: string, signal?: AbortSignal) => getJson<PeerComparison>(api('peers', { id }), signal)
