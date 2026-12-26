import { rangeStart, type StructureRow } from './wtiStructure.ts'
import type { SeasonalChart } from '../../shared/types/inventoryIntel.ts'

// US physical flows & SPR on Market Pulse: stored EIA weekly series from /api/eia/<id>, the listed and
// archival CL1 − CL2 rows of the WTI structure chart (lib/wtiStructure.ts) and the five-year averages of
// /api/inventory-intel/seasonal (inventory_intel.seasonal.SeasonalSeries). This module only aligns and differences:
//  - weeks sit on their EIA week-ending date (the observation date); the WPSR release follows on the next Wednesday
//  - a change or a net value needs both weeks / both series for the same week, nothing is filled
//  - a gap of more than ten days between weeks breaks the line (an empty row), never bridged

const DAY = 86_400_000
export const MAX_WEEK_GAP_DAYS = 10
export const WPSR_LAG_DAYS = 5

export const EIA_SERIES = {
  cushing: 'cushing_crude_stocks_weekly', utilization: 'us_refinery_utilization_weekly', inputs: 'us_refiner_crude_inputs_weekly',
  spr: 'us_spr_crude_stocks_weekly', imports: 'us_crude_imports_weekly', exports: 'us_crude_exports_weekly'
} as const

export const FLOW_RANGES = ['1Y', '3Y', '5Y', '10Y', 'All'] as const
export type FlowRange = typeof FLOW_RANGES[number]
const RANGE_MONTHS: Record<Exclude<FlowRange, 'All'>, number> = { '1Y': 12, '3Y': 36, '5Y': 60, '10Y': 120 }

export type Week = { date: string; value: number }
const finite = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)
export const dayMs = (date: string) => Date.parse(`${date}T00:00:00Z`)

/** Valid weekly observations, oldest first, divided by `scale` (kb → mb, kb/d → mb/d). */
export function weeks(points: Array<{ date: string; value?: unknown }>, scale = 1): Week[] {
  return points.filter(p => finite(p.value)).map(p => ({ date: p.date.slice(0, 10), value: (p.value as number) / scale }))
    .sort((a, b) => a.date.localeCompare(b.date))
}

const consecutive = (a: string, b: string) => Math.round((dayMs(b) - dayMs(a)) / DAY) === 7

/** The latest week and its change from the week exactly seven days earlier (null when that week is missing). */
export function latestChange(series: Week[]) {
  const latest = series.at(-1), prior = series.at(-2)
  if (!latest) return null
  return { ...latest, prior: prior && consecutive(prior.date, latest.date) ? prior : null,
    change: prior && consecutive(prior.date, latest.date) ? latest.value - prior.value : null }
}

/** a − b for weeks both series report; weeks only one series has are left out. */
export function difference(a: Week[], b: Week[]): Week[] {
  const other = new Map(b.map(w => [w.date, w.value]))
  return a.flatMap(w => other.has(w.date) ? [{ date: w.date, value: w.value - other.get(w.date)! }] : [])
}

/** Week-on-week change, only between consecutive weeks. */
export function weeklyChanges(series: Week[]): Week[] {
  return series.slice(1).flatMap((w, i) => consecutive(series[i].date, w.date) ? [{ date: w.date, value: w.value - series[i].value }] : [])
}

/** Trailing n-week mean ending at each week; empty unless all n consecutive weeks are reported. */
export function movingAverage(series: Week[], n = 4): Week[] {
  return series.flatMap((w, i) => {
    if (i < n - 1) return []
    const run = series.slice(i - n + 1, i + 1)
    return run.every((r, j) => j === 0 || consecutive(run[j - 1].date, r.date))
      ? [{ date: w.date, value: run.reduce((s, r) => s + r.value, 0) / n }] : []
  })
}

/**
 * Five-year averages of seasonal charts (one per year) keyed by the actual week ending of that year. A slot without all
 * comparison years has no mean and is skipped; slots after the latest observation are not plotted.
 */
export function seasonalAverage(charts: Array<SeasonalChart | null | undefined>, scale = 1): Map<string, number> {
  const out = new Map<string, number>()
  for (const chart of charts) {
    for (const row of chart?.rows ?? []) {
      if (row.current_period && finite(row.mean) && row.n >= chart!.window) out.set(row.current_period, row.mean / scale)
    }
  }
  return out
}

export function windowStart(end: string, range: FlowRange, first: string) {
  return range === 'All' ? first : rangeStart(end, RANGE_MONTHS[range])
}

/** Merge weekly series on their dates within [start, end]; a gap over ten days inserts an empty row so lines break. */
export function weeklyRows<K extends string>(series: Record<K, Week[]>, start: string, end: string) {
  const maps = Object.fromEntries(Object.entries(series).map(([k, v]) => [
    k,
    new Map((v as Week[]).map(w => [
      w.date,
      w.value
    ]))
  ])) as Record<K, Map<string, number>>
  const dates = [...new Set(Object.values(series).flatMap(v => (v as Week[]).map(w => w.date)))].filter(d => d >= start && d <= end).sort()
  const rows: Array<{ date: string; t: number } & Partial<Record<K, number | null>>> = []
  dates.forEach((date, i) => {
    if (i && (dayMs(date) - dayMs(dates[i - 1])) / DAY > MAX_WEEK_GAP_DAYS) {
      const t = dayMs(dates[i - 1]) + 7 * DAY
      rows.push({ date: new Date(t).toISOString().slice(0, 10), t } as typeof rows[number])
    }
    const row = { date, t: dayMs(date) } as typeof rows[number]
    for (const key of Object.keys(maps) as K[]) (row as Record<string, unknown>)[key] = maps[key].get(date) ?? null
    rows.push(row)
  })
  return rows
}

/** Scheduled WPSR release day for a week ending (Wednesday after; a holiday moves it to Thursday). */
export const wpsrRelease = (weekEnding: string) => new Date(dayMs(weekEnding) + WPSR_LAG_DAYS * DAY).toISOString().slice(0, 10)

export type SpreadPoint = StructureRow & { t: number }

/** Daily CL1 − CL2 rows of the WTI structure chart within [start, end], with a time coordinate. */
export function spreadRows(rows: StructureRow[], start: string, end: string): SpreadPoint[] {
  return rows.filter(r => r.date >= start && r.date <= end).map(r => ({ ...r, t: dayMs(r.date) }))
}

/**
 * Shared crosshair between a daily and a weekly chart: the receiving chart shows its latest point
 * on or before the hovered date, so a week ending shows its session.
 */
export function syncAtOrBefore(ticks: ReadonlyArray<{ value: unknown }>, data: { activeLabel?: string | number }) {
  const at = Number(data.activeLabel)
  if (!Number.isFinite(at)) return -1
  let index = -1
  ticks.forEach((tick, i) => {
    if (Number(tick.value) <= at) index = i
  })
  return index
}

/**
 * Crosshair mapping for a weekly WPSR chart receiving a hovered session: the latest week released (WPSR rule, Wednesday 10:30 ET,
 * before that day's settlement) on or before the session, so a session never shows a week that was not yet published.
 */
export function syncReleasedBy(ticks: ReadonlyArray<{ value: unknown }>, data: { activeLabel?: string | number }) {
  return syncAtOrBefore(ticks, { activeLabel: Number(data.activeLabel) - WPSR_LAG_DAYS * DAY })
}

// Signed log axis for CL1 − CL2: y = sign(v)·ln(1 + |v|). Every value keeps its position order and sign (nothing is
// clipped), so −$58 (2020-04-20) and ±$1 moves fit one chart; ticks are labelled with the actual $/bbl.
export const symlog = (v: number) => Math.sign(v) * Math.log1p(Math.abs(v))
export const unsymlog = (y: number) => Math.sign(y) * Math.expm1(Math.abs(y))
const SYMLOG_STEPS = [0, 1, 5, 20, 100, 500]

/** Actual-value ticks spanning [min, max] (and 0) for the signed log axis, with the outermost ticks beyond the data. */
export function symlogTicks(values: number[]) {
  const lo = Math.min(0, ...values), hi = Math.max(0, ...values)
  const outer = (v: number) => SYMLOG_STEPS.find(s => s >= Math.abs(v)) ?? Math.ceil(Math.abs(v))
  const low = -outer(lo), high = outer(hi)
  return [...SYMLOG_STEPS.slice(1).reverse().map(s => -s), ...SYMLOG_STEPS].filter(t => t >= low && t <= high)
}
