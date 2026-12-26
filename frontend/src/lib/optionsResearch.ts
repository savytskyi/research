import type { ChainAnalyticsResult } from '../../shared/types/optionsGamma.ts'
import type { Discovery } from './instrumentSelection.ts'
import { fetchJson, postJson } from './http.ts'

export type Instrument = {
  key: string; id: string; kind: string; symbol: string; name: string; sources: string[]; venue?: string | null
  collection_status?: 'retired' | 'disabled'
}
export type CollectionAttempt = string | { status?: string; reason?: string; detail?: string; error?: string; observations?: number }
export type CollectionState = {
  expected?: string; through?: string | null; status?: string; checked_at?: string; source?: string
  capture_closed?: boolean; missing?: string[]; attempts?: Record<string, CollectionAttempt>
}
export type CollectionRow = Instrument & { expected: string; collection: CollectionState | null }
type Collection = { checked_at: string | null; rows: CollectionRow[]; candidates: Instrument[] }

export type VolatilitySeries = {
  provider: string; method: string; reference: string; kind: string; tenor_days: number | null
}
export type ShorterRanking = {
  lookback: string | null; first: string; last: string; observations: number
  rank: number | null; percentile: number | null
}

export const rankingWindow = (row: ShorterRanking) => row.lookback ?? `${row.observations} sessions`

export type VolatilitySummary = {
  series: VolatilitySeries; iv: number | null; rank: number | null; percentile: number | null
  low: number | null; high: number | null; change: number | null; first: string | null; last: string | null
  expected: string; requested_from: string; observations: number; expected_observations: number
  shorter_ranking?: ShorterRanking | null; full_coverage: boolean; status: string; available_at: string | null; provenance: string | null
  iv_minus_rv: number | null; iv_rv_ratio: number | null
}
export type VolatilityRow = CollectionRow & {
  summary: VolatilitySummary | null
  realized: { value: number | null; end: string | null; status?: string; series?: VolatilitySeries } | null
}
type Monitor = { lookback: string; lookbacks: string[]; rows: VolatilityRow[] }
type PriceSource = { provider: string; basis: string; reference?: string; currency?: string }
type Point = [string, number | null]
export type InstrumentVolatility = {
  instrument: Instrument; primary: VolatilitySeries | null; lookback: string; lookbacks: string[]
  series: { summary: VolatilitySummary; points: [string, number | null, number | null, number | null][] }[]
  prices: Point[]; price_source: PriceSource | null
  realized: Point[]; realized_source: PriceSource | VolatilitySeries | null
  term_structure: { series: VolatilitySeries; session_date: string; observed_at: string | null; close: number }[][]
}

export type ChainInstrument = { id: string; symbol: string; name: string; kind: string; currency: string; providers: string[]; venue?: string }
export type Expirations = {
  status: string; issues?: string[]; expirations?: { date: string; series: string }[]
  price_day?: string; reference_price?: number | null; price_source?: PriceSource
}
export type ChainRequest = {
  instrument: string; provider: string; expiry: string; series: string; minStrike: string; maxStrike: string
}
export type ChainQuote = {
  bid: number | null; ask: number | null; last: number | null; volume: number | null; open_interest: number | null
  tick_at: string | null; captured_at: string; market_data: string | null; indicative: boolean | null; delay_minutes: number | null
  greeks: {
    implied_volatility: number | null; delta: number | null; gamma: number | null; theta: number | null;
    vega: number | null; rho: number | null; source: string | null
  } | null
}
export type ChainListing = {
  contract: { strike: string; right: 'C' | 'P'; series: string; venue: string; quote_currency: string; multiplier: string }
  reference: { provider: string; namespace: string; value: string }
  quote: ChainQuote | null
}

type Chain = {
  status: string; issues?: string[]; provider?: string; captured_at?: string; analytics?: ChainAnalyticsResult | null
  contracts?: ChainListing[]
}

const prefix = '/api/options/research/'
function read<T>(path: string, params: Record<string, string>, signal: AbortSignal) {
  return fetchJson<T>(`${prefix}${path}?${new URLSearchParams(params)}`, { signal })
}

export const optionsResearch = {
  monitor: (lookback: string, signal: AbortSignal, query = '') => read<Monitor>('monitor', { lookback, query }, signal),
  instrument: (instrument: string, lookback: string, signal: AbortSignal) =>
    read<InstrumentVolatility>('instrument', { instrument, lookback }, signal),
  collection: (signal: AbortSignal) => read<Collection>('collection', {}, signal),
  updateCollection: (action: 'restore' | 'add' | 'remove', instruments?: string[]) =>
    postJson<{ ok: boolean }>(prefix + 'collection', { action, instruments }),
  discoverInstrument: (scope: 'scan' | 'collection' | 'watchlist', symbol: string, signal: AbortSignal, conId?: number) =>
    postJson<Discovery>(prefix + 'discover-instrument', { scope, symbol, conId }, { signal }),
  chainInstruments: (signal: AbortSignal) => read<{ instruments: ChainInstrument[] }>('chain-instruments', {}, signal),
  expirations: (instrument: string, provider: string, signal: AbortSignal) =>
    postJson<Expirations>(prefix + 'expirations', { instrument, provider }, { signal }),
  chain: (params: ChainRequest, signal: AbortSignal) => postJson<Chain>(prefix + 'chain', params, { signal })
}

const providerNames: Record<string, string> = { ibkr: 'IBKR', fred: 'FRED', cboe: 'Cboe', yahoo: 'Yahoo Finance', deribit: 'Deribit', kraken: 'Kraken', saxo: 'Saxo' }
export const providerName = (value: string) => providerNames[value] ?? value
export const words = (value: string) => value.replaceAll('_', ' ')
export const classes: Record<string, string> = { stock: 'Equities', etf: 'ETFs', index: 'Indices', future: 'Futures', crypto: 'Crypto' }
const methodNames: Record<string, string> = {
  OPTION_IMPLIED_VOLATILITY: 'Broker underlying IV',
  cboe_published_index: 'Cboe published index',
  deribit_dvol_index: 'DVOL index',
  ibkr_generic_tick_106: 'Indicative broker IV',
  legacy_boris_expiry_near_atm: 'Boris near-ATM expiry IV',
  legacy_boris_atm_total_variance_30d: 'Boris near-ATM constant-maturity IV'
}
export const methodName = (value: string) => methodNames[value] ?? words(value)
export const seriesKey = (series: VolatilitySeries) => [series.provider, series.kind, series.method, series.reference, series.tenor_days].join('/')
export const seriesName = (series: VolatilitySeries) =>
  `${providerName(series.provider)} · ${methodName(series.method)}${series.tenor_days ? ` · ${series.tenor_days}D` : ''}`

export function numberText(value: number | null | undefined, digits = 1, suffix = '', signed = false) {
  return value == null ? '—' : `${signed && value > 0 ? '+' : ''}${value.toFixed(digits)}${suffix}`
}

export const percent = (value: number | null | undefined) => numberText(value == null ? null : value * 100, 1, '%')
export const volPoints = (value: number | null | undefined) => numberText(value == null ? null : value * 100, 1, ' pp', true)
