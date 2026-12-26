import { dayMs, movingAverage, weeks, type Week } from './usPhysicalFlows.ts'

// US Production & Growth on Market Pulse. Two stored EIA series, never mixed:
//  - weekly WPSR field production WCRFPUS2 (/api/eia/us_crude_production_weekly), an estimate published each Wednesday
//  - monthly field production MCRFPUS2 (/api/eia-petroleum?id=MCRFPUS2, Petroleum Supply Monthly, built on EIA-914),
//    whose MoM/YoY come prepared by eia/petroleum_build.py `indicators` (exact prior calendar month/year)
// This module adds only the weekly arithmetic: the trailing 4-week average (lib/usPhysicalFlows.ts movingAverage) and its
// change from 52 weeks (364 days) earlier, the repository's weekly year-ago rule (energy/time.py prior_year).

const DAY = 86_400_000
export const WEEKLY_ID = 'us_crude_production_weekly'
export const MONTHLY_ID = 'MCRFPUS2'
export const YEAR_AGO_DAYS = 364
/** Both EIA series are published in MBBL/D, EIA's domestic "thousand barrels per day" (= kb/d). */
export const SOURCE_UNIT = 'MBBL/D'

export type MonthlyPoint = {
  date: string;
  value: number | null;
  yoy?: number | null;
  yoy_pct?: number | null;
  first_seen_at?: string | null;
  release_date?: string | null
}
export type Growth = { date: string; value: number; base: number; abs: number; pct: number | null }
export type Month = { date: string; value: number; yoy: number | null; yoyPct: number | null; firstSeen: string | null }

const finite = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)

/** Change of each week against the week ending exactly 52 weeks earlier; a week without that base has no value. */
export function yearAgo(series: Week[]): Growth[] {
  const byDate = new Map(series.map(w => [w.date, w.value]))
  return series.flatMap(w => {
    const baseDate = new Date(dayMs(w.date) - YEAR_AGO_DAYS * DAY).toISOString().slice(0, 10)
    const base = byDate.get(baseDate)
    if (base == null) return []
    return [{ date: w.date, value: w.value, base, abs: w.value - base, pct: base ? (w.value - base) / Math.abs(base) * 100 : null }]
  })
}

/** Weekly production, its 4-week average and the 4-week average's year-ago growth, all kb/d. */
export function weeklyProduction(points: Array<{ date: string; value?: unknown }>) {
  const weekly = weeks(points)
  const average = movingAverage(weekly, 4)
  return { weekly, average, growth: yearAgo(average) }
}

/** Reported months, oldest first, with the published year-ago change; nothing is recomputed or filled. */
export function monthlyProduction(points: MonthlyPoint[]): Month[] {
  return points.filter(p => finite(p.value)).map(p => ({
    date: p.date.slice(0, 10), value: p.value as number,
    yoy: finite(p.yoy) ? p.yoy : null, yoyPct: finite(p.yoy_pct) ? p.yoy_pct : null, firstSeen: p.first_seen_at ?? null
  })).sort((a, b) => a.date.localeCompare(b.date))
}

/**
 * Adds the monthly series to weekly chart rows: each week carries the value of the calendar month its week ending falls in,
 * so the month is drawn as a step across its own weeks. A month EIA has not published (yet) stays null.
 */
export function withMonths<R extends { date: string }>(rows: R[], months: Month[], pick: (m: Month) => number | null) {
  const byMonth = new Map(months.map(m => [m.date.slice(0, 7), pick(m)]))
  return rows.map(r => ({ ...r, monthly: byMonth.get(r.date.slice(0, 7)) ?? null }))
}

/** The latest week and its change from the week exactly seven days earlier. */
export function latestWeek(series: Week[]) {
  const latest = series.at(-1), prior = series.at(-2)
  if (!latest) return null
  const change = prior && Math.round((dayMs(latest.date) - dayMs(prior.date)) / DAY) === 7 ? latest.value - prior.value : null
  return { ...latest, change }
}
