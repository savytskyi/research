import type { Tone } from './marketPulse.ts'
import type { CompactSignal, ConditionNode, Observation, SignalClass, SignalRecord, SignalState, SignalUsage, Tri } from '../../shared/types/tradingSignals.ts'
import { fetchJson, withTimeout } from './http.ts'

// Presentation helpers for the Signal Monitor. Every state, threshold and observation comes from /api/trading-signals.

export async function signalRequest<T>(endpoint: string, params = new URLSearchParams(), timeout = 30_000, signal?: AbortSignal): Promise<T> {
  return fetchJson<T>(
    `/api/trading-signals/${endpoint}?${params}`,
    {
      cache: 'no-store',
      signal: withTimeout(timeout, signal),
      failure: 'Signal Monitor unavailable'
    }
  )
}

export const STATE_LABEL: Record<SignalState, string> = {
  active: 'Active', pending_confirmation: 'Awaiting confirmation', inactive: 'Inactive', unknown: 'Unknown',
  invalidated: 'Invalidated', expired: 'Expired'
}

export const USAGE_LABEL: Record<SignalUsage, string> = {
  fundamental_context: 'Fundamental context', market_confirmation: 'Market confirmation', risk_flag: 'Risk flag'
}

/** Direction colours only for directional classifications; risk flags are amber, never green or red. */
export function classTone(c: SignalClass): Tone {
  return c === 'bullish' ? 'positive' : c === 'bearish' ? 'negative' : c === 'risk' ? 'warning' : 'neutral'
}

export function stateTone(s: SignalState): Tone {
  return s === 'active' ? 'neutral' : s === 'pending_confirmation' || s === 'invalidated' || s === 'expired' ? 'warning' : 'muted'
}

export function triLabel(r: Tri) {
  return r === true ? 'met' : r === false ? 'not met' : 'unknown'
}

export function triTone(r: Tri): Tone {
  return r === true ? 'neutral' : r === false ? 'muted' : 'warning'
}

const OP: Record<string, string> = { '<': '<', '<=': '≤', '>': '>', '>=': '≥', '==': '=', '!=': '≠', in: 'in', not_in: 'not in' }
export const opSymbol = (op: string | null | undefined) => (op ? OP[op] ?? op : '')

export function formatValue(value: unknown, unit?: string | null): string {
  if (value == null) return '—'
  if (typeof value === 'boolean') return value ? 'yes' : 'no'
  if (Array.isArray(value)) return value.join(' / ')
  if (typeof value !== 'number') return String(value)
  if (!Number.isFinite(value)) return '—'
  const abs = Math.abs(value)
  const digits = unit === 'z' ? 2 : abs >= 1000 ? 0 : abs >= 100 ? 1 : 2
  const text = abs.toLocaleString('en-US', { maximumFractionDigits: digits, minimumFractionDigits: unit === 'z' ? 2 : 0 })
  const sign = value < 0 ? '−' : ''
  const suffix = !unit || unit === 'label' || unit === 'bool' ? '' : unit === 'z' ? 'σ' : unit === 'percentile' ? ' pct' : unit === '%' ? '%' : ` ${unit}`
  return `${sign}${text}${suffix}`
}

export const strengthPercent = (s: number | null | undefined) => (s == null ? '—' : `${Math.round(s * 100)}%`)

/** One-line statement of a metric leaf: "Crude z −2.00σ ≤ −1.50σ (draw_z)". */
export function leafText(node: ConditionNode): string {
  if (node.kind === 'signal') return `${node.label ?? node.signal}: ${node.state ? STATE_LABEL[node.state] : 'unknown'}`
  const unit = node.observation?.unit
  const value = node.observation?.status === 'ok' ? formatValue(node.observation.value, unit) : node.observation?.status ?? 'missing'
  const thr = node.compared_with ? `${formatValue(node.threshold, unit)} (${node.threshold_name})`
    : `${formatValue(node.threshold, unit)}${node.threshold_name ? ` ($${node.threshold_name})` : ''}`
  return `${value} ${opSymbol(node.op)} ${thr}`
}

export function nodeHeading(node: ConditionNode): string {
  switch (node.kind) {
    case 'all': return 'All of'
    case 'any': return 'Any of'
    case 'none': return 'None of'
    case 'not': return 'Not'
    case 'at_least': return `At least ${node.k} of ${node.n} (${node.satisfied} met)`
    default: return node.label ?? ''
  }
}

/** Observation age label: monthly figures are lagging context and say so. */
export function observationStamp(o: Pick<Observation, 'period' | 'cadence' | 'available_at'>) {
  if (!o.period) return '—'
  const period = o.cadence === 'monthly' ? o.period.slice(0, 7) : o.period.slice(0, 10)
  const published = o.available_at ? ` · published ${o.available_at.slice(0, 16).replace('T', ' ')}${o.available_at.length > 10 ? ' UTC' : ''}` : ''
  return `${o.cadence} ${period}${published}`
}

export function transitionLabel(t: string | null) {
  return t == null ? '' : ({ triggered: 'triggered', confirmed: 'confirmed', candidate: 'awaiting confirmation', invalidated: 'invalidated',
    expired: 'expired', lapsed: 'lapsed', became_unknown: 'became unknown', resolved: 'data restored' } as Record<string, string>)[t] ?? t
}

export const SECTION_ORDER: Array<{ state: SignalState; title: string; empty: string }> = [
  { state: 'active', title: 'Active', empty: 'No candidate rule is active.' },
  { state: 'pending_confirmation', title: 'Awaiting confirmation', empty: 'No rule is waiting for confirmation.' },
  { state: 'invalidated', title: 'Invalidated', empty: 'No rule is currently invalidated.' },
  { state: 'expired', title: 'Expired', empty: 'No active rule has outlived its expiry.' },
  { state: 'unknown', title: 'Unknown — missing or stale data', empty: 'Every rule has the data it needs.' },
  { state: 'inactive', title: 'Inactive', empty: 'No rule is inactive.' }
]

/** The list-row shape of a full record (mirrors trading_signals.api.compact), for an unstored evaluation. */
export function toCompact(r: SignalRecord): CompactSignal {
  return {
    id: r.id, title: r.title, family: r.family, classification: r.classification, usage: r.usage, horizons: r.horizons,
    research_status: r.research_status, state: r.state, previous_state: r.previous_state, transition: r.transition, strength: r.strength,
    confidence: r.confidence, observed_through: r.observed_through, cadences: r.cadences, activated_at: r.activated_at,
    active_since: r.active_since, triggered_by: r.triggered_by, missing_confirmations: r.missing_confirmations, reasons: r.reasons,
    evidence_groups: r.evidence_groups,
    missing_data: r.missing_data.map(o => ({ metric: o.metric, label: o.label, reason: o.reason })),
    stale_data: r.stale_data.map(o => ({ metric: o.metric, label: o.label, reason: o.reason, period: o.period })),
    supporting: r.supporting.filter(e => e.result === true).length, contradicting: r.contradicting.filter(e => e.result === true).length,
    inputs: r.observations.map(o => ({ metric: o.metric, value: o.value, unit: o.unit, period: o.period, status: o.status }))
  }
}
