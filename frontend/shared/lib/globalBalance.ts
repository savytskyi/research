import type { GlobalBalance, GlobalBalanceMonth } from '../types/marketPulse.ts'

// Implied global oil balance for the Market Pulse chart. The balance itself comes from the STEO engine
// (steo/build.py balance(): world production − world consumption, × calendar days); this module only reshapes one
// prepared release and accumulates its monthly volumes over a chosen window. Nothing is stitched across releases.

type SteoPoint = { period: string; value: number; status: string; volume?: number }
/** The fields of a prepared STEO vintage (data/derived/steo/<vintage>.json) used here. */
export type SteoBalancePage = {
  vintage: string; released?: string | null; source?: string | null
  series: Record<string, { definition?: string | null } | undefined>
  curves: Record<string, SteoPoint[] | undefined>
}

export const CUMULATIVE_SPANS = [3, 6, 12, 24] as const
export type CumulativeSpan = typeof CUMULATIVE_SPANS[number]
export const DEFAULT_SPAN: CumulativeSpan = 12

/** Calendar days in a YYYY-MM month (leap years included). */
export function monthDays(period: string) {
  const [year, month] = period.split('-').map(Number)
  return new Date(Date.UTC(year, month, 0)).getUTCDate()
}

export function addMonths(period: string, count: number) {
  const [year, month] = period.split('-').map(Number)
  const date = new Date(Date.UTC(year, month - 1 + count, 1))
  return date.toISOString().slice(0, 7)
}

/** One release's balance with production and consumption for the tooltip. */
export function globalBalanceFromSteo(page: SteoBalancePage, context: { latestVintage?: string | null; vintages?: string[] } = {}): GlobalBalance {
  const production = new Map((page.curves.papr_world ?? []).map(p => [p.period, p.value]))
  const consumption = new Map((page.curves.patc_world ?? []).map(p => [p.period, p.value]))
  const warnings: string[] = []
  const months: GlobalBalanceMonth[] = (page.curves.balance ?? []).map(p => {
    const days = monthDays(p.period)
    const volume = p.volume ?? p.value * days
    if (Math.abs(volume - p.value * days) > 1e-6) warnings.push(`${p.period}: stored volume does not equal balance × ${days} days.`)
    return { period: p.period, days, balance: p.value, volume, production: production.get(p.period) ?? null,
      consumption: consumption.get(p.period) ?? null, status: p.status === 'historical' ? 'historical' as const : 'estimate_forecast' as const }
  }).sort((a, b) => a.period.localeCompare(b.period))
  const latestVintage = context.latestVintage ?? page.vintage
  if (latestVintage !== page.vintage) warnings.unshift(`STEO ${latestVintage} has no world production/consumption pair; showing STEO ${page.vintage}.`)
  return {
    vintage: page.vintage, released: page.released ?? null, source: page.source ?? null, latestVintage,
    observationMonth: months.filter(m => m.status === 'historical').at(-1)?.period ?? null,
    definitions: { production: page.series.papr_world?.definition ?? null, consumption: page.series.patc_world?.definition ?? null },
    months, vintages: context.vintages ?? [page.vintage], warnings
  }
}

export type CumulativeRow = GlobalBalanceMonth & { cumulative: number }

/**
 * Accumulates `span` calendar months ending at `end` (default: the observation month), starting from zero at the
 * window start. Months the release does not publish are listed in `missing`, never filled.
 */
export function cumulativeBalance(data: Pick<GlobalBalance, 'months' | 'observationMonth'>, span: number, end = data.observationMonth) {
  if (!end) return { start: null, end: null, rows: [] as CumulativeRow[], missing: [] as string[] }
  return accumulate(data.months, addMonths(end, 1 - span), end)
}

function accumulate(months: GlobalBalanceMonth[], start: string, end: string) {
  const byPeriod = new Map(months.map(m => [m.period, m]))
  const rows: CumulativeRow[] = [], missing: string[] = []
  let total = 0
  for (let period = start; period <= end; period = addMonths(period, 1)) {
    const month = byPeriod.get(period)
    if (!month) {
      missing.push(period)
      continue
    }
    total += month.volume
    rows.push({ ...month, cumulative: total })
  }
  return { start, end, rows, missing }
}

const MONTH = /^(\d{4})-(0[1-9]|1[0-2])$/

/** First and last month the release publishes a balance for. */
export function publishedRange(data: Pick<GlobalBalance, 'months'>) {
  return { first: data.months[0]?.period ?? null, last: data.months.at(-1)?.period ?? null }
}

export type CustomRange =
  | { ok: false; error: string }
  | (ReturnType<typeof accumulate> & { ok: true; months: number; days: number; total: number | null; historical: number; forecast: number })

/**
 * Accumulates the inclusive YYYY-MM interval [start, end] of one release, from zero at the start of `start`. The
 * interval must lie inside the release's published range; it is never clamped or extended. Months missing inside the
 * range are listed, not filled, and `days` counts only the calendar days of published months.
 */
export function cumulativeRange(data: Pick<GlobalBalance, 'months' | 'vintage'>, start: string, end: string): CustomRange {
  for (const [label, value] of [['Start', start], ['End', end]] as const)
    if (!MONTH.test(value)) return { ok: false, error: `${label} month ${value ? `"${value}" ` : ''}is not a valid YYYY-MM month.` }
  if (start > end) return { ok: false, error: `Start month ${start} is after end month ${end}.` }
  const { first, last } = publishedRange(data)
  if (!first || !last) return { ok: false, error: `STEO ${data.vintage} publishes no balance months.` }
  if (start < first || end > last)
    return { ok: false, error: `STEO ${data.vintage} publishes ${first} to ${last}; ${start < first ? start : end} is outside that range.` }
  const window = accumulate(data.months, start, end)
  return { ...window, ok: true, months: window.rows.length + window.missing.length,
    days: window.rows.reduce((sum, row) => sum + row.days, 0), total: window.rows.at(-1)?.cumulative ?? null,
    historical: window.rows.filter(row => row.status === 'historical').length,
    forecast: window.rows.filter(row => row.status !== 'historical').length }
}
