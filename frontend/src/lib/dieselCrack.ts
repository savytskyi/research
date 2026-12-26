import type { DieselCrackPoint, DieselCrackSeasonal, DieselCrackSummary, DieselCrackVariant } from '../types/pricing'
import { ordinal } from '../../shared/lib/format.ts'
export { ordinal }

export const GALLONS_PER_BARREL = 42

/** USD/gallon → USD/barrel (× 42); USD/barrel unchanged. Other units are rejected, never guessed. */
export function toUsdPerBarrel(value: number, unit: string): number {
  if (unit === 'USD/gallon') return value * GALLONS_PER_BARREL
  if (unit === 'USD/barrel') return value
  throw new Error(`Unsupported price unit: ${unit}`)
}

/** Crack in USD/bbl: 42 × diesel (USD/gal) − crude (USD/bbl). */
export const crackValue = (dieselUsdGallon: number, crudeUsdBarrel: number) => toUsdPerBarrel(dieselUsdGallon, 'USD/gallon') - crudeUsdBarrel

export const BASIS_GROUPS: Array<{ basis: DieselCrackVariant['basis']; label: string }> = [
  { basis: 'spot', label: 'Physical spot assessments (EIA)' },
  { basis: 'futures_settlement', label: 'Futures proxy · final daily settlements' },
  { basis: 'futures_bar', label: 'Futures proxy · IBKR daily bar close' },
]

/** Short badge for how the two legs are timed and matched. */
export function timingBadge(variant: Pick<DieselCrackVariant, 'timing'>): { label: string; caution: boolean } {
  switch (variant.timing) {
    case 'differently_timed': return { label: 'Spot · same date, different assessment windows', caution: true }
    case 'same_date_spot': return { label: 'Spot · same date', caution: false }
    case 'same_month_futures': return { label: 'Futures · same session, same delivery month', caution: false }
    case 'mixed_months_futures': return { label: 'Futures · front ranks, delivery months differ', caution: true }
  }
}

/** History rows for the crack and its two legs, all in USD/bbl. A point without a crack has no legs drawn either. */
export function historyRows(points: DieselCrackPoint[]) {
  return points.map(p => ({
    date: p.date, value: p.value, diesel: p.value == null ? null : p.product ?? null, crude: p.value == null ? null : p.crude ?? null,
  }))
}

/** Week-of-year rows for the seasonal chart: 5Y min–max band, median, latest and previous year. */
export function seasonalRows(seasonal: DieselCrackSeasonal) {
  return seasonal.rows.map(row => ({
    date: `W${String(row.week).padStart(2, '0')}`,
    range: row.min != null && row.max != null ? [row.min, row.max] as [number, number] : null,
    median: row.median, current: row.current, previous: row.previous,
  }))
}

export function signed(value: number | null | undefined, digits = 2) {
  if (value == null || !Number.isFinite(value)) return '—'
  const rounded = Number(value.toFixed(digits))
  return rounded === 0 ? (0).toFixed(digits) : `${rounded > 0 ? '+' : ''}${rounded.toFixed(digits)}`
}

export const multiple = (value: number | null | undefined) => value == null || !Number.isFinite(value) ? '—' : `${value.toFixed(1)}×`

/** One sentence describing the level against its 5Y and pre-2020 references, or why it cannot be judged. */
export function levelSentence(summary: DieselCrackSummary): string {
  const latest = summary.latest
  if (!latest) return summary.reason || 'No observations.'
  const parts = [`$${latest.value.toFixed(2)}/bbl on ${latest.date}`]
  if (summary.median5y != null) parts.push(`${multiple(summary.ratioToMedian5y)} the trailing 5Y median ($${summary.median5y.toFixed(2)}), ${ordinal(summary.percentile5y!)} percentile`)
  else parts.push(`5Y statistics unavailable: ${summary.reason5y}`)
  if (summary.normalMedian != null && summary.normalWindow) parts.push(`${multiple(summary.ratioToNormal)} the ${summary.normalWindow[0].slice(
    0,
    4
  )}–${summary.normalWindow[1].slice(
    0,
    4
  )} median ($${summary.normalMedian.toFixed(2)})`)
  return parts.join(' · ') + '.'
}

/** The variant to show first: the requested one if present, else the declared primary, else the first with data. */
export function pickVariant(variants: DieselCrackVariant[], requested: string | null, primary: string) {
  return variants.find(v => v.id === requested) ?? variants.find(v => v.id === primary && v.latestDate)
    ?? variants.find(v => v.latestDate) ?? variants[0]
}
