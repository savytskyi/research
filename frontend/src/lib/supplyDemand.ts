import type { BalanceState, Direction, Effect, WaterfallStep } from '../../shared/types/supplyDemand.ts'
import type { Tone } from './marketPulse.ts'

// Presentation helpers for the Supply & Demand page. Every statistic comes from /api/supply-demand.

// Validated against the dark panel surface (dataviz validator). Increase/decrease and build/draw use the blue/amber
// pair of Inventory Intelligence; totals are neutral gray.
export const INCREASE = '#2a9fc9'
export const DECREASE = '#b87c14'
export const TOTAL = '#8b98a8'
/** Fixed colour per publisher (identity follows the source in every chart, never its rank); slots 1-5 of the validated
 * dark palette. One chart never shows two series of the same publisher. */
export const SOURCE_COLORS: Record<string, string> = {
  eia_crude_and_condensate: '#3987e5', eia_total_liquids: '#3987e5', steo_crude: '#d95926', steo_liquids: '#d95926', steo_demand: '#d95926',
  opec_secondary: '#199e70', opec_direct: '#c98500', jodi_production: '#d55181', jodi_exports: '#d55181'
}
/** Charts of the country drill-down: each holds series with one shared definition family, at most five lines. */
export const COUNTRY_CHARTS: Array<{ id: string; title: string; series: string[] }> = [
  { id: 'liquids', title: 'Total liquids production', series: ['steo_liquids', 'eia_total_liquids'] },
  { id: 'crude', title: 'Crude production by source', series: ['eia_crude_and_condensate', 'steo_crude', 'opec_secondary', 'opec_direct', 'jodi_production'] },
  { id: 'other', title: 'Consumption and exports', series: ['steo_demand', 'jodi_exports'] }
]

const sign = (x: number, signed: boolean) => x < 0 ? '−' : signed && x > 0 ? '+' : ''

/** kb/d with thousands separators; signed adds + for positive changes. */
export function formatKbd(value: number | null | undefined, signed = false, unit = true) {
  if (value == null || !Number.isFinite(value)) return '—'
  const rounded = Math.round(Math.abs(value))
  return `${rounded === 0 ? '' : sign(value, signed)}${rounded.toLocaleString('en-US')}${unit ? ' kb/d' : ''}`
}

/** Levels in million barrels per day (input is kb/d). */
export function formatMbd(value: number | null | undefined) {
  if (value == null || !Number.isFinite(value)) return '—'
  return `${(value / 1000).toLocaleString('en-US', { minimumFractionDigits: 2, maximumFractionDigits: 2 })} mb/d`
}

export function formatShare(value: number | null | undefined) {
  if (value == null || !Number.isFinite(value)) return '—'
  return `${sign(value, true)}${Math.abs(value).toFixed(0)}%`
}

/** Tightening is the bullish side of the balance; colours follow Market Pulse. */
export function directionTone(direction: Direction | Effect): Tone {
  switch (direction) {
    case 'tightening': return 'positive'
    case 'loosening': return 'negative'
    case 'no_clear_direction': return 'warning'
    case 'neutral': return 'neutral'
    default: return 'muted'
  }
}

export const DIRECTION_LABEL: Record<Direction, string> = {
  tightening: 'Tightening', loosening: 'Loosening', no_clear_direction: 'No clear direction', unknown: 'Insufficient evidence'
}
export const STATE_LABEL: Record<BalanceState, string> = {
  deficit: 'Implied stock draw', surplus: 'Implied stock build', within_uncertainty: 'Within revision uncertainty', unknown: 'Unknown'
}

/** ISO alpha-2 country from the URL, or null. */
export function countryFromSearch(value: string | null): string | null {
  return value && /^[A-Za-z]{2}$/.test(value) ? value.toUpperCase() : null
}

export type WaterfallBar = WaterfallStep & { range: [number, number]; running: number }

/** Floating bars: each change spans from the running total before it to the one after; totals rise from the axis
 * floor. The returned domain does not start at zero, so the page says so. */
export function waterfallBars(steps: WaterfallStep[]): { bars: WaterfallBar[]; domain: [number, number] } {
  let running = 0
  const bars: WaterfallBar[] = []
  for (const step of steps) {
    if (step.type === 'total') {
      running = step.value
      bars.push({ ...step, range: [running, running], running })
    } else {
      const next = running + step.value
      bars.push({ ...step, range: [Math.min(running, next), Math.max(running, next)], running: next })
      running = next
    }
  }
  const values = bars.flatMap(b => b.range)
  const lo = Math.min(...values), hi = Math.max(...values)
  const pad = Math.max((hi - lo) * 0.15, 50)
  const floor = Math.floor((lo - pad) / 100) * 100
  const domain: [number, number] = [floor, Math.ceil((hi + pad) / 100) * 100]
  for (const bar of bars) if (bar.type === 'total') bar.range = [floor, bar.value]
  return { bars, domain }
}

/** Largest increases and decreases by the chosen change, ignoring rows without one. */
export function movers<T extends { mom: number | null; yoy: number | null }>(rows: T[], basis: 'mom' | 'yoy', limit = 8) {
  const valued = rows.filter(r => r[basis] != null && r[basis] !== 0)
  return {
    increases: valued.filter(r => r[basis]! > 0).sort((a, b) => b[basis]! - a[basis]!).slice(0, limit),
    decreases: valued.filter(r => r[basis]! < 0).sort((a, b) => a[basis]! - b[basis]!).slice(0, limit)
  }
}

/** Rows keyed by period for a multi-source chart; a source missing in a month stays null (the line breaks). */
export function mergeSeries(series: Array<{ id: string; points: Array<{ period: string; value: number; status?: string }> }>) {
  const rows = new Map<string, Record<string, number | string | null>>()
  for (const s of series) {
    for (const p of s.points) {
      const row = rows.get(p.period) ?? { period: p.period }
      row[s.id] = p.value
      if (p.status && p.status !== 'historical') row[`${s.id}_forecast`] = 1
      rows.set(p.period, row)
    }
  }
  return [...rows.values()].sort((a, b) => String(a.period).localeCompare(String(b.period)))
}

export const OPECPLUS_LABEL: Record<string, string> = { subject: 'OPEC+ (quota)', exempt: 'OPEC (exempt)', other: 'OPEC+ partner' }

export function groupLabel(opec: boolean | null, opecplus: string | null) {
  if (opecplus) return OPECPLUS_LABEL[opecplus] ?? opecplus
  return opec ? 'OPEC' : 'Non-OPEC+'
}
