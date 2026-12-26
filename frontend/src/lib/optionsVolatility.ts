import type { TimePoint } from '../../shared/types/data'
import type { VolatilityContract, VolatilityDailyRow, VolatilityHistoryContract, VolatilityHistoryRun } from '../types/options'

/** Volatility concepts; never compared or substituted across categories. Mirrors lib/volatility.py. */
export const VOLATILITY_CATEGORIES = {
  market_options_iv: 'Market options IV (our CL futures options)',
  external_benchmark: 'External benchmark (OVX, CVOL)',
  forecast_uncertainty: 'Forecast uncertainty (EIA STEO bands)',
  realized: 'Realized (settlements)',
} as const
export type VolatilityCategory = keyof typeof VOLATILITY_CATEGORIES

export const compareOffsets = { none: 0, '1D': 86_400_000, '1W': 7 * 86_400_000 } as const
export type CompareKey = keyof typeof compareOffsets

/** Values from invalid calculations are never shown, even if a number was stored. */
const usable = (row: Pick<VolatilityContract, 'quality'>, value: number | null) => row.quality === 'invalid' ? null : value


/** Latest run at or before `target`; null when the history does not reach back that far. */
export function curveAt(history: VolatilityHistoryRun[], target: number) {
  let found: VolatilityHistoryRun | null = null
  for (const run of history) if (Date.parse(run.timestamp) <= target) found = run
  return found
}

/** Category rows for the term-structure chart. Earlier curves match by contract, not by rank. */
export function termStructureRows(contracts: VolatilityContract[], compare: VolatilityHistoryRun | null = null): TimePoint[] {
  const earlier = new Map((compare?.contracts || []).map(row => [row.contract, row]))
  return contracts.map(row => {
    const previous = earlier.get(row.contract)
    return {
      date: row.contract,
      iv: usable(row, row.impliedVolatility),
      forward: row.forwardQuality === 'invalid' ? null : row.forwardVolatility,
      atm: usable(row, row.atmVolatility),
      ...(compare ? { compare: previous ? usable(previous, previous.impliedVolatility) : null } : {})
    }
  })
}

/** Time series of one contract's cumulative, ATM and forward IV across stored curves. */
export function contractHistory(history: VolatilityHistoryRun[], contract: string): TimePoint[] {
  return history.flatMap(run => {
    const row: VolatilityHistoryContract | undefined = run.contracts.find(item => item.contract === contract)
    return row ? [{
      date: run.timestamp,
      iv: usable(
        row,
        row.impliedVolatility
      ),
      atm: usable(
        row,
        row.atmVolatility
      ),
      forward: usable(
        row,
        row.forwardVolatility
      )
    }] : []
  })
}

const FLAG_LABELS: Record<string, string> = {
  live: 'Live', delayed: 'Delayed', frozen: 'Frozen quotes', stale_quotes: 'Stale quotes', partial_chain: 'Partial chain',
  insufficient_strikes: 'Insufficient strikes', calculation_invalid: 'Calculation invalid', near_expiry: 'Near expiry',
  forward_fallback: 'Futures mid unavailable', no_forward: 'No futures price', underlying_moved: 'Futures moved during snapshot',
  non_positive_future_price: 'Volatility methods require a strictly positive futures price',
  k0_put_only: 'K0 put only', k0_call_only: 'K0 call only', k0_unquoted: 'K0 unquoted', unknown_feed: 'Unknown feed', rate_fallback: 'Fallback rate'
}

export function flagLabels(flags: string[]) {
  return flags.map(flag => FLAG_LABELS[flag] || flag.replaceAll('_', ' '))
}

// Trading metrics (schema 2) ---------------------------------------------------------------------------
const METRIC_STATUS: Record<string, string> = {
  insufficient_history: 'Insufficient history',
  no_settlements: 'No settlement history',
  gap: 'Missing settlement session',
  stale: 'Latest settlement missing',
  non_positive_price: 'Non-positive settlement',
  no_current_value: 'No current value',
  flat_history: 'Flat history',
  not_bracketed: 'Wing does not reach 25Δ',
  sparse_strikes: 'Strikes too sparse near 25Δ',
  non_monotonic_delta: 'Inconsistent smile',
  no_smile: 'No stored smile',
  invalid_curve: 'Unreliable curve',
  partial: 'One wing only',
  no_atm: 'No ATM IV',
  not_calculated: 'Not calculated',
  invalid_point: 'Unreliable IV point',
  no_eligible_expiry: 'No eligible expiry',
  negative_variance: 'Negative variance',
  unavailable: 'Unavailable',
  disabled: 'Disabled'
}

/** Why a metric has no value, e.g. "Insufficient history · 1 of 21". Never a fake zero. */
export function metricStatus(item: { status: string; observations?: number; required?: number } | null | undefined) {
  if (!item) return 'Not published'
  const label = METRIC_STATUS[item.status] || item.status.replaceAll('_', ' ')
  return item.status === 'insufficient_history' && item.required != null ? `${label} · ${item.observations ?? 0} of ${item.required}` : label
}

/** Vol points (IV − RV, RR, fly), signed. */
export function volPoints(value: number | null | undefined, digits = 1) {
  return value == null || !Number.isFinite(value) ? '—' : `${value > 0 ? '+' : ''}${value.toFixed(digits)} vp`
}

/** Daily rows for the history chart: focus-contract ATM IV, its RV, IV − RV, 30-day ATM IV and OVX. */
export function dailyHistoryRows(daily: VolatilityDailyRow[]): TimePoint[] {
  return daily.map(row => ({ date: row.tradingDate, atm: row.atmIv, rv: row.rv, spread: row.ivRvSpread, atm30: row.atmIv30d, ovx: row.ovx }))
}

/** Whether any daily row has a value for `key` (series without data are hidden, not drawn as zero). */
export function hasSeries(rows: TimePoint[], key: string) {
  return rows.some(row => typeof row[key] === 'number')
}
