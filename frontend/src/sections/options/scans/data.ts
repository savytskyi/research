import type { ShorterRanking } from '../../../lib/optionsResearch.ts'
import { fetchApi, fetchJson } from '../../../lib/http.ts'
import type { InstrumentChoice } from '../../../lib/instrumentSelection.ts'
import type { ChainQuote, VolatilitySeries } from '../../../lib/optionsResearch.ts'

export type Numeric = number | string | null | undefined
export type Rule = string | number | boolean | null
export type Rules = Record<string, Rule>
export type Mode = { id: string; family: string; diagnostic: boolean; rules: Rules; regimes: Record<string, Rules> }
export type Setup = {
  instruments: InstrumentChoice[]; futures: string[]; exact_futures: string[]; providers: string[]
  universes?: { id: string; name: string; instruments: string[]; unresolved: string[] }[]
  brokers: string[]; modes: Mode[]; defaults: { instruments: string[]; strategies: string[] }; lookbacks: string[]
}
export type ScanKind = 'strategy' | 'margin'
export type MarginMode = 'theoretical' | 'automatic' | 'broker_comparison'
export type Instrument = { key: string; min_strike?: number; max_strike?: number; next_earnings?: string; series?: string[] }
export type Settings = {
  instruments: Instrument[]; provider: string; fallback: string; strategies: string[]; regime: string
  overrides: Record<string, Rules>; lookback: string; rvReturns: number; brokers: string[]; marginMode: MarginMode
  targetDelta: number; targetDte: number; tolerance: number; expiration: string; side: 'both' | 'P' | 'C'
  quantity: number; pricing: string; strikeFallback: boolean; timeout: number | ''; previewLimit: number
  comparisonCurrency: string; marginShortlist: number; minRom: number | ''; maxCapital: number | ''
  ranking: string; resultLimit: number | ''
}

export function defaults(setup: Setup, kind: ScanKind): Settings {
  return {
    instruments: setup.defaults.instruments.map(key => ({ key })), provider: setup.providers[0] ?? '',
    fallback: '', strategies: setup.defaults.strategies, regime: 'mid_iv', overrides: {},
    lookback: '1Y', rvReturns: 30, brokers: setup.brokers,
    marginMode: kind === 'margin' && setup.brokers.length ? 'broker_comparison' : 'theoretical',
    targetDelta: 0.30, targetDte: 45, tolerance: 10, expiration: '', side: 'both', quantity: 1,
    pricing: 'bid_ask', strikeFallback: true, timeout: kind === 'strategy' ? '' : 90, previewLimit: 40, comparisonCurrency: '',
    marginShortlist: 12, minRom: '', maxCapital: '', ranking: 'ranking', resultLimit: ''
  }
}

export function scanPreset(settings: Settings, kind: ScanKind, brokers: string[]) {
  const { instruments, provider, fallback, timeout, lookback, rvReturns, marginMode } = settings
  const shared = {
    instruments, provider, fallback: fallback && fallback !== provider ? [fallback] : [],
    timeout_seconds: timeout === '' ? undefined : timeout, volatility_lookback: lookback, rv_returns: rvReturns,
    margin: {
      mode: marginMode, brokers: marginMode === 'theoretical' ? [] : brokers,
      comparison_currency: settings.comparisonCurrency || null,
      preview_limit_per_broker: settings.previewLimit, shortlist_per_strategy: settings.marginShortlist,
      filters: { min_return_on_margin: settings.minRom === '' ? null : settings.minRom / 100,
        max_initial_capital: settings.maxCapital === '' ? null : settings.maxCapital }
    }
  }
  return kind === 'margin' ? {
    ...shared, target_dte: settings.expiration ? 45 : settings.targetDte,
    expiration_tolerance: settings.expiration ? 10 : settings.tolerance,
    expiration: settings.expiration || null, target_delta: settings.targetDelta,
    quantity: settings.quantity, rights: settings.side === 'both' ? ['P', 'C'] : [settings.side],
    pricing: settings.pricing, allow_strike_fallback: settings.strikeFallback
  } : {
    ...shared, strategies: settings.strategies, volatility_regime: settings.regime,
    overrides: Object.fromEntries(settings.strategies.filter(id => settings.overrides[id]).map(id => [id, settings.overrides[id]]))
  }
}

type Underlying = { kind: string; id: string }
export type Contract = {
  underlying: Underlying; venue: string; series: string; expiration: string; strike: string; right: 'P' | 'C'
  multiplier: string; strike_currency: string; quote_currency: string; settlement_currency: string
  exercise_style: string; settlement: string; deliverable: string
}
export type Quote = ChainQuote & { contract: Contract; provider: string; underlying_price: number | null }
export type Leg = { contract: Contract; quantity: string }
export type Volatility = {
  iv: Numeric; rank: Numeric; percentile: Numeric; realized: Numeric; status: string
  series: VolatilitySeries | null; iv_session: string | null; observations: number
  shorter_ranking?: ShorterRanking | null
}
export type Payoff = {
  kind: string; max_profit: Numeric; max_loss: Numeric; unbounded_profit: boolean; unbounded_loss: boolean; breakevens: string[]
}
type Capital = {
  currency: string; initial_capital: Numeric; maintenance_impact: Numeric
  return_on_margin: Numeric; annualized_return_on_margin: Numeric; return_numerator: Numeric
  fx_rates: { source_currency: string; target_currency: string; rate: string; source: string }[]
}
export type Broker = {
  estimate: {
    broker: string; method: string | null; currency: string | null; estimated_at: string; account_specific: boolean
    initial_change: Numeric; maintenance_change: Numeric; generic_margin_impact: Numeric; unavailable_reason: string | null
  }
  comparison: Capital
}
export type Margin = {
  order: { candidate: { legs: Leg[] }; limit_prices: string[] }
  premium: string; transaction_currency: string; days_to_expiration: number | null; loss_status: string
  theoretical_maximum_loss: Numeric; theoretical_capital_requirement: Numeric; theoretical_basis: string | null
  theoretical: Capital; comparison_currency: string; return_basis: string | null; selected_method: string
  brokers: Broker[]
}
type Greeks = { delta: Numeric; gamma: Numeric; theta: Numeric; vega: Numeric; rho: Numeric }
export type Candidate = {
  candidate: { strategy: string; legs: Leg[] }; days_to_expiration: number | null; as_of: string; provider: string
  premium: { currency: string; midpoint: Numeric; bid_ask: Numeric }; pricing: 'midpoint' | 'bid_ask'
  payoff: Payoff; greeks: Greeks; quotes: Quote[]; underlying_price: Numeric; price_source: string | null
  market_data: string[]; indicative: boolean | null; return_on_risk: Numeric; credit_on_width: Numeric
  projected_roi: Numeric; price_ratio: Numeric; historical_move_percentile: Numeric; ranking: string[]; margin: Margin | null
}
export type Edge = {
  contract: Contract; bid: Numeric; ask: Numeric; model_price: Numeric; net_edge: Numeric
  bid_iv: number; model_iv: number; surface_z: number | null
  hedge: { contract: Contract; bid_ask_credit: Numeric; model_credit: Numeric; net_edge: Numeric; max_loss: Numeric } | null
}
export type VolumeRatio = {
  put_volume: Numeric; call_volume: Numeric; ratio: Numeric
  observed_puts: number; listed_puts: number; observed_calls: number; listed_calls: number
}
export type Short = {
  selection_method: string; quote: Quote; margin: Margin
  selection_reference_price: Numeric; selection_reference_source: string | null
}
export type InstrumentResult = {
  instrument: Underlying; status: string; volatility: Volatility; collected_at?: string | null
  attempts: { provider: string; status: string; issues: string[] }[]
  issues?: string[]; rows?: Short[]
  evaluations?: Record<string, { candidates: Candidate[]; overpriced: Edge[]; put_call: VolumeRatio | null; issues: string[] }>
}
export type Progress = {
  type: 'progress'; stage: string; completed: number; total: number; instrument: string | null; strategy: string | null
}
type ScanEvent = Progress | { type: 'instrument'; result: InstrumentResult } |
  { type: 'end'; status: 'complete' | 'cancelled' } | { type: 'error'; error: string }

const prefix = '/api/options/research/'

export function loadSetup(signal: AbortSignal) {
  return fetchJson<Setup>(prefix + 'scan-setup', { signal })
}

export async function scanStream(
  id: string, kind: ScanKind, preset: ReturnType<typeof scanPreset>, signal: AbortSignal,
  onOpen: () => void, receive: (event: ScanEvent) => void
) {
  const response = await fetchApi(prefix + 'scan', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ id, kind, preset }), signal
  })
  if (!response.ok || !response.body) {
    const body = await response.json().catch(() => null)
    throw new Error(body?.error || 'The Options scan could not start.')
  }
  onOpen()
  const reader = response.body.getReader()
  const decoder = new TextDecoder()
  let pending = ''
  let ended = false
  let incompleteEvent = false
  try {
    while (!ended) {
      const { value, done } = await reader.read()
      if (done) break
      const lines = (pending + decoder.decode(value, { stream: true })).split('\n')
      pending = lines.pop() ?? ''
      for (const line of lines) {
        if (!line.trim()) continue
        let event: ScanEvent
        try {
          event = JSON.parse(line) as ScanEvent
        } catch {
          // A forced stop can interrupt the worker halfway through an event.
          incompleteEvent = true
          continue
        }
        if (event.type === 'error') throw new Error(event.error)
        if (event.type === 'end' && event.status !== 'cancelled' && incompleteEvent) {
          throw new Error('The scan returned an incomplete result.')
        }
        receive(event)
        if (event.type === 'end') {
          ended = true
          break
        }
      }
    }
    if (!ended) throw new Error('The connection ended before the scan finished.')
  } finally {
    if (!ended) await reader.cancel().catch(() => undefined)
    reader.releaseLock()
  }
}

export const instrumentKey = (instrument: Underlying) => `${instrument.kind}:${instrument.id}`
export const modeName = (id: string) => id.replaceAll('_', ' ').replace(/^./, c => c.toUpperCase())
export function numeric(value: Numeric) {
  if (value == null || value === '') return null
  const converted = Number(value)
  return Number.isFinite(converted) ? converted : null
}

export function bestBroker(margin: Margin | null, brokers: string[]) {
  if (!margin || brokers.length < 2) return null
  const capitals = brokers.map(id => {
    const broker = margin.brokers.find(row => row.estimate.broker === id)
    if (!broker || broker.estimate.unavailable_reason || broker.comparison.currency !== margin.comparison_currency) return null
    return numeric(broker.comparison.initial_capital)
  })
  if (capitals.some(value => value == null || value <= 0)) return null
  const smallest = Math.min(...capitals.map(value => value!))
  const winners = brokers.filter((_, index) => capitals[index] === smallest)
  return winners.length === 1 ? { id: winners[0], savings: 1 - smallest / Math.max(...capitals.map(value => value!)) } : null
}
