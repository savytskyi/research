// Display helpers for the event database. Every number comes from /api/events; nothing is estimated.
import type { EventDisplayStatus, EventMetric } from '../../shared/types/events'

const UNIT_SHORT: Record<string, string> = { 'million barrels': 'mb', 'kb/d': 'kb/d', 'percentage points': 'pp' }

function digits(units: string) {
  return units === 'kb/d' ? 0 : units === 'percentage points' ? 1 : 2
}

/** Value in the metric's units; changes and surprises carry an explicit sign. */
export function formatMetricValue(value: number | null | undefined, metric: Pick<EventMetric, 'units' | 'basis'>, signed = metric.basis === 'change') {
  if (value == null || !Number.isFinite(value)) return '—'
  const text = Math.abs(value).toLocaleString('en-US', { minimumFractionDigits: digits(metric.units), maximumFractionDigits: digits(metric.units) })
  const sign = value < 0 ? '−' : signed && value > 0 ? '+' : ''
  return `${sign}${text} ${UNIT_SHORT[metric.units] ?? metric.units}`
}

export function unitHint(metric: Pick<EventMetric, 'units' | 'basis'>) {
  if (metric.units === 'million barrels') return 'weekly change, million bbl (e.g. -1.8m or -700k)'
  if (metric.units === 'Bcf') return 'weekly change in Bcf (e.g. −70 for a draw or +30 for a build)'
  if (metric.units === 'percentage points') return 'weekly change, percentage points (e.g. +0.4)'
  return `${metric.basis === 'change' ? 'weekly change' : 'weekly level'}, ${metric.units} (e.g. 13450)`
}

export function formatZ(z: number | null | undefined) {
  if (z == null || !Number.isFinite(z)) return '—'
  return `${z > 0 ? '+' : z < 0 ? '−' : ''}${Math.abs(z).toFixed(2)}σ`
}

export function formatPercentile(p: number | null | undefined) {
  if (p == null || !Number.isFinite(p)) return null
  const n = Math.round(p)
  const suffix = n % 100 >= 11 && n % 100 <= 13 ? 'th' : ({ 1: 'st', 2: 'nd', 3: 'rd' } as Record<number, string>)[n % 10] ?? 'th'
  return `${n}${suffix} pct`
}

/** "in 2d 3h", "in 42m 10s", "2h ago". */
export function countdown(target: string | null, now: number) {
  if (!target) return 'unscheduled'
  const ms = Date.parse(target) - now
  const abs = Math.abs(ms)
  const d = Math.floor(abs / 86_400_000), h = Math.floor(abs / 3_600_000) % 24, m = Math.floor(abs / 60_000) % 60, s = Math.floor(abs / 1000) % 60
  const text = d ? `${d}d ${h}h` : h ? `${h}h ${m}m` : `${m}m ${s}s`
  return ms >= 0 ? `in ${text}` : `${text} ago`
}

/** Client-side status so the badge flips at the release time without a reload (server grace: 30h). */
export function liveStatus(status: EventDisplayStatus, scheduledAt: string | null, now: number, graceHours = 30): EventDisplayStatus {
  if (status === 'released' || status === 'cancelled' || !scheduledAt) return status
  const scheduled = Date.parse(scheduledAt)
  if (now < scheduled) return 'upcoming'
  return now < scheduled + graceHours * 3_600_000 ? 'awaiting' : 'overdue'
}

export const STATUS_STYLE: Record<EventDisplayStatus, string> = {
  upcoming: 'border-accent/40 text-accent-text',
  awaiting: 'border-amber/50 text-amber',
  overdue: 'border-negative/50 text-negative',
  released: 'border-positive/40 text-positive',
  cancelled: 'border-edge text-muted'
}

export const STATUS_LABEL: Record<EventDisplayStatus, string> = {
  upcoming: 'Upcoming', awaiting: 'Awaiting data', overdue: 'Overdue', released: 'Released', cancelled: 'Cancelled'
}

export function newYorkTime(iso: string | null) {
  if (!iso) return '—'
  return new Intl.DateTimeFormat('en-US', {
    timeZone: 'America/New_York',
    weekday: 'short',
    month: 'short',
    day: 'numeric',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23'
  })
    .format(new Date(iso)) + ' ET'
}

export const SCHEDULE_NOTE: Record<string, string> = {
  rule: 'regular calendar rule',
  holiday_rule: 'federal holiday that week: delayed by rule (verify against the EIA schedule)',
  override: 'manually confirmed time'
}

export const RELEASE_NOTE: Record<string, string> = {
  schedule_confirmed: 'collected shortly after the scheduled time',
  schedule_unconfirmed: 'scheduled time; collection time not recorded',
  schedule_rule_historical: 'historical: scheduled time by calendar rule',
  collected_late: 'collected long after the scheduled time; exact release time unknown',
  seen_before_schedule: 'data collected before the scheduled time: calendar needs an override'
}

/** Neutral colours for above (cyan) / below (amber) consensus; no bullish/bearish reading is implied. */
export function surpriseTone(metric: EventMetric) {
  if (metric.surprise_abs == null || metric.surprise_abs === 0) return 'text-slate-200'
  return metric.surprise_abs > 0 ? 'text-cyan' : 'text-amber'
}
