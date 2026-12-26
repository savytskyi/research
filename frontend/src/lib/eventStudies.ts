// Display helpers for Event Studies. Every number comes from /api/events/study; nothing is estimated.
import type { SampleLevel, StudySummary } from '../types/eventStudies'

export interface StudyForm {
  instrument: string
  horizon: string
  measure: 'change' | 'pct'
  metric: string
  surprise: 'any' | 'positive' | 'negative'
  z_bucket: string
  surprise_min: string
  conditions: string
  date_from: string
  date_to: string
  curve: 'any' | 'backwardation' | 'contango'
  inventory: 'any' | 'above_5y' | 'below_5y'
  min_days_to_expiry: string
  timing: 'all' | 'verified'
}

export const DEFAULT_FORM: StudyForm = {
  instrument: 'cl_m1', horizon: 't+5', measure: 'change', metric: 'crude_inventories', surprise: 'any', z_bucket: '',
  surprise_min: '', conditions: '', date_from: '', date_to: '', curve: 'any', inventory: 'any', min_days_to_expiry: '', timing: 'all'
}

/** Presets for the questions the page is built for. Conditions use actuals because consensus is entered by hand. */
export const PRESETS: Array<{ label: string; form: Partial<StudyForm> }> = [
  { label: 'Crude draw ≥ 5 mb', form: { conditions: 'crude.actual<=-5', z_bucket: '', surprise: 'any' } },
  { label: 'Crude draw + gasoline build', form: { conditions: 'crude.actual<0; gasoline.actual>0', z_bucket: '', surprise: 'any' } },
  { label: 'Crude surprise ≤ −1σ', form: { metric: 'crude_inventories', z_bucket: 'le_-1', conditions: '', surprise: 'any' } },
  { label: 'All releases', form: { conditions: '', z_bucket: '', surprise: 'any', surprise_min: '' } }
]

/** Query string for /api/events/study: empty and default values are left out; surprise filters only with a metric. */
export function studyQuery(form: StudyForm, type = 'eia_wpsr') {
  const q = new URLSearchParams({ type, instrument: form.instrument, horizon: form.horizon, measure: form.measure })
  const surpriseFilter = form.surprise !== 'any' || form.z_bucket || form.surprise_min.trim()
  if (form.metric) q.set('metric', form.metric)
  if (surpriseFilter && form.metric) {
    if (form.surprise !== 'any') q.set('surprise', form.surprise)
    if (form.z_bucket) q.set('z_bucket', form.z_bucket)
    if (form.surprise_min.trim()) q.set('surprise_min', form.surprise_min.trim())
  }
  for (const key of ['conditions', 'date_from', 'date_to', 'min_days_to_expiry'] as const) {
    if (form[key].trim()) q.set(key, form[key].trim())
  }
  if (form.curve !== 'any') q.set('curve', form.curve)
  if (form.inventory !== 'any') q.set('inventory', form.inventory)
  if (form.timing !== 'all') q.set('timing', form.timing)
  return q
}

/** Signed reaction in its unit: "+0.42 $/bbl", "−0.15%". */
export function formatReaction(value: number | null | undefined, unit: string) {
  if (value == null || !Number.isFinite(value)) return '—'
  const sign = value > 0 ? '+' : value < 0 ? '−' : ''
  if (unit === '%') return `${sign}${Math.abs(value).toFixed(2)}%`
  return `${sign}${Math.abs(value).toFixed(Math.abs(value) < 1 ? 3 : 2)} $/bbl`
}

export function formatNumber(value: number | null | undefined, digits = 2) {
  if (value == null || !Number.isFinite(value)) return '—'
  return `${value < 0 ? '−' : ''}${Math.abs(value).toFixed(digits)}`
}

export function hasStatistics(summary: StudySummary) {
  return summary.sample === 'small' || summary.sample === 'ok'
}

export const SAMPLE_STYLE: Record<SampleLevel, string> = {
  none: 'border-edge text-muted',
  insufficient: 'border-negative/50 text-negative',
  small: 'border-amber/50 text-amber',
  ok: 'border-positive/40 text-positive'
}

export const SAMPLE_LABEL: Record<SampleLevel, string> = {
  none: 'No events', insufficient: 'Too few events: statistics withheld', small: 'Small sample', ok: 'Adequate sample'
}

/** Equal-width histogram bins over the individual reactions (for the distribution chart). */
export function histogram(values: number[], bins = 12) {
  const finite = values.filter(Number.isFinite)
  if (!finite.length) return []
  const min = Math.min(...finite), max = Math.max(...finite)
  if (min === max) return [{ from: min, to: max, mid: min, count: finite.length }]
  const width = (max - min) / bins
  const counts = Array.from({ length: bins }, (_, i) => ({ from: min + i * width, to: min + (i + 1) * width, mid: min + (i + 0.5) * width, count: 0 }))
  for (const v of finite) counts[Math.min(bins - 1, Math.floor((v - min) / width))].count += 1
  return counts
}

export const POINT_LABEL: Record<string, string> = {
  't-30': 'T−30', 't-5': 'T−5', ref: 'T0', 't+1': '+1m', 't+5': '+5m', 't+15': '+15m', 't+30': '+30m', 't+60': '+60m',
  settle: 'Settle', next_settle: 'Next settle', d0: 'Release close', d1: '+1 session', d3: '+3 sessions', d5: '+5 sessions'
}

export const EXCLUDED_LABEL: Record<string, string> = {
  date: 'outside date range', no_consensus: 'no consensus recorded', no_surprise_z: 'no surprise z-score', surprise: 'surprise filter',
  condition: 'condition not met', condition_missing: 'condition metric missing', regime: 'regime filter', regime_missing: 'regime unknown',
  expiry: 'front month too close to expiry', timing: 'event time unverified'
}
