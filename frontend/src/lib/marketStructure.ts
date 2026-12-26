import type {
  Agreement, CalendarPoint, CalendarSeries, CurveCoverage, CurveProduct, Distribution, Note, ObservationQuality, SpreadBasis, SpreadRow, StructureReading
} from '../../shared/types/marketStructure.ts'
import type { Tone } from './marketPulse.ts'
import { formatOrdinal } from '../../shared/lib/format.ts'

// Presentation helpers for the Market Structure page. Every statistic comes from /api/market-structure.

const minus = (x: number) => (x < 0 ? '−' : '')

/** Quoted units: USD/gallon spreads keep four decimals (0.0001 tick), barrels two. Never converts units. */
export function formatSpread(value: number | null | undefined, unit: string, signed = false) {
  if (value == null || !Number.isFinite(value)) return '—'
  const digits = unit === 'USD/gallon' ? 4 : 2
  const sign = value < 0 ? '−' : signed && value > 0 ? '+' : ''
  return `${sign}${Math.abs(value).toFixed(digits)}`
}

export const unitShort = (unit: string) => unit === 'USD/barrel' ? '$/bbl' : unit === 'USD/gallon' ? '$/gal' : unit

export function formatUsd(value: number | null | undefined) {
  if (value == null || !Number.isFinite(value)) return '—'
  return `${minus(value)}$${Math.abs(value).toLocaleString('en-US', { maximumFractionDigits: 0 })}`
}

export const ordinal = (p: number | null | undefined) => formatOrdinal(p)

export function agreementTone(a: Agreement): Tone {
  return a === 'agree' ? 'positive' : a === 'disagree' ? 'negative' : a === 'neutral' ? 'neutral' : 'muted'
}

export function readingTone(r: StructureReading): Tone {
  return r === 'bullish' ? 'positive' : r === 'bearish' ? 'negative' : r === 'neutral' ? 'neutral' : 'muted'
}

export function freshnessTone(status: string): Tone {
  return status === 'current' || status === 'closed' ? 'neutral' : status === 'stale' ? 'warning' : 'muted'
}

const QUALITY_LABEL: Record<ObservationQuality, string> = {
  settlement: 'settlement', derived_settlement: 'fallback settlement', live: 'live quote', mixed: 'mixed sources',
}

/** Short label of where a price came from; a derived (options-collector) settlement is never shown as a plain one. */
export function qualityLabel(quality: ObservationQuality | null | undefined) {
  return quality ? QUALITY_LABEL[quality] ?? quality : null
}

export function qualityTone(quality: ObservationQuality | null | undefined): Tone {
  return quality === 'derived_settlement' || quality === 'mixed' ? 'warning' : quality ? 'neutral' : 'muted'
}

const COVERAGE_LABEL: Record<CurveCoverage['state'], string> = {
  settlement: 'settled', derived_settlement: 'fallback', live: 'live', mixed: 'mixed', stale: 'stale', closed: 'market closed',
  not_entitled: 'no permission', not_collected: 'not collected', unavailable: 'n/a',
}

/** Chip label of a product's data state ("HO no permission", "RB not collected"). */
export function coverageLabel(coverage: CurveCoverage | undefined) {
  return coverage ? COVERAGE_LABEL[coverage.state] ?? coverage.state : 'n/a'
}

/** Roll-safe change when the spread is listed (same contracts), else the series change. */
export function preferredChange(row: SpreadRow, horizon: 'daily' | 'weekly') {
  const same = row.changes?.[`${horizon}_same_contracts`]
  const plain = row.changes?.[horizon]
  if (same && same.value != null) return { value: same.value, baseline: same.baseline_date, sameContracts: true, roll: plain?.roll ?? false, reason: null }
  return { value: plain?.value ?? null, baseline: plain?.baseline_date ?? null, sameContracts: false, roll: plain?.roll ?? false,
    reason: same?.reason ?? plain?.reason ?? null }
}

export type CurveChartRow = { month: string; [series: string]: string | number | null }

/** Curve chart rows keyed by delivery month (not rank), so a previous curve lines up with the same contracts. */
export function curveRows(product: CurveProduct, dates: string[]): CurveChartRow[] {
  const history = product.history ?? []
  const months = new Set<string>()
  const series = dates.map(date => history.find(h => h.date === date)).filter((h): h is NonNullable<typeof h> => !!h)
  for (const curve of series) for (const c of curve.contracts) months.add(c.delivery_month)
  return [...months].sort().map(month => {
    const row: CurveChartRow = { month }
    for (const curve of series) row[curve.date] = curve.contracts.find(c => c.delivery_month === month)?.price ?? null
    return row
  })
}

/** Previous-curve choices: the prior session, about one week and about one month before the latest, and the oldest. */
export function curveBaselines(product: CurveProduct): string[] {
  const dates = (product.history ?? []).map(h => h.date)
  const latest = dates.at(-1)
  if (!latest) return []
  const before = (days: number) => {
    const target = new Date(Date.parse(latest) - days * 86_400_000).toISOString().slice(0, 10)
    return [...dates].reverse().find(d => d <= target) ?? null
  }
  const picks = [dates.at(-2) ?? null, before(7), before(28), dates[0]]
  return [...new Set(picks.filter((d): d is string => !!d && d !== latest))]
}

export function histogramRows(d: Distribution | undefined, current: number | null | undefined) {
  return (d?.histogram ?? []).map(b => ({
    mid: (b.low + b.high) / 2, low: b.low, high: b.high, count: b.count,
    current: current != null && current >= b.low && (current < b.high || b.high === d!.histogram.at(-1)!.high)
  }))
}

const NOTE_TOPIC_ORDER: Note['topic'][] = ['structure', 'products', 'regional', 'quality']

/** Interpretation notes grouped by topic for display. Every note is kept and keeps its order inside its topic; nothing is rewritten. */
export function noteGroups(notes: Note[]): Array<{ topic: Note['topic']; notes: Note[] }> {
  const topics = [...NOTE_TOPIC_ORDER, ...notes.map(n => n.topic).filter(t => !NOTE_TOPIC_ORDER.includes(t))]
  return [...new Set(topics)].map(topic => ({ topic, notes: notes.filter(n => n.topic === topic) })).filter(g => g.notes.length)
}

/** Badge text and style per observation basis. The three bases are always rendered as distinct rows, never merged. */
export const BASIS_TAG: Record<SpreadBasis, { label: string; className: string; title: string }> = {
  listed: { label: 'listed', className: 'border-cyan/40 bg-cyan/10 text-cyan', title: 'Listed futures contracts (current contract dashboard)' },
  spot: { label: 'spot', className: 'border-slate-400/40 bg-slate-400/10 text-slate-200', title: 'EIA spot price assessments, not futures' },
  archival: { label: 'archival', className: 'border-dashed border-amber/40 text-amber/80', title: 'EIA archival futures ranks; series ends 2024-04-05' },
}

export const MONTHS =['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

export const GROUP_LABEL: Record<string, string> = {
  wti_calendar: 'WTI calendar spreads', intercommodity: 'Brent', crack: 'Crack spreads', product_calendar: 'Product calendar spreads',
  other: 'Other energy spreads'
}

/** One session of the WTI vs Brent calendar-spread chart: each product's own M1 − Mn bar-close point (if published). */
export type CalendarRow = { date: string; CL: number | null; BZ: number | null; points: Partial<Record<'CL' | 'BZ', CalendarPoint>> }

/** CL and BZ M1 − M<ranks> on one date axis. Each product keeps its own sessions: a date one product lacks stays null
 * for it (a gap), an unproven session stays null with its reason; nothing is filled, interpolated or joined. */
export function calendarRows(series: CalendarSeries[], ranks: number): CalendarRow[] {
  const byDate = new Map<string, CalendarRow>()
  for (const s of series.filter(x => x.ranks === ranks)) {
    for (const p of s.points) {
      const row = byDate.get(p.date) ?? { date: p.date, CL: null, BZ: null, points: {} }
      row[s.product] = p.value
      row.points[s.product] = p
      byDate.set(p.date, row)
    }
  }
  return [...byDate.values()].sort((a, b) => a.date.localeCompare(b.date))
}
