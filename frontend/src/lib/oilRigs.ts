import { rigChartPoints } from './drilling.ts'
import { releaseStatus, type ReleaseCalendar, type ReleaseStatus } from '../../shared/lib/releaseSchedule.ts'

// U.S. Oil-Directed Rig Count on Market Pulse. Baker Hughes weekly U.S. oil rigs from
// the existing /api/rigs endpoint (clean/rigs/us_rig_count_weekly.csv, column oil_rigs). Nothing is collected again.
//  - Chart: actual report dates from START_DATE onward; gaps longer than ten days stay broken (rigChartPoints).
//  - Changes: the latest report minus the report n weeks earlier, matched within ±TOLERANCE_DAYS so a holiday-shifted
//    Wednesday/Thursday release still pairs with its regular Friday. No match leaves the change empty, never filled.
//  - Changes use the full history, so the 52-week change is available at the start of the chart window.

export const START_DATE = '2023-01-01'
export const CHANGE_WEEKS = [4, 13, 52] as const
export const TOLERANCE_DAYS = 3
/** Dark green, shared with the other Market Pulse inventory and positioning panels (validated on the #10161f surface). */
export { BARRELS_COLOR as RIG_COLOR } from './specPositioning.ts'

const DAY = 86_400_000

export type RigInput = { date: string; oil: number | null }
export type RigObservation = { date: string; rigs: number }
export type RigChange = { weeks: number; prior: RigObservation | null; change: number | null }
export type OilRigs = {
  rows: Array<{ date: string; rigs: number | null }>
  latest: RigObservation | null
  changes: RigChange[]
  first: string | null
  status: ReleaseStatus | null
}

const finite = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)

export function observations(points: RigInput[]): RigObservation[] {
  return points.filter(p => finite(p.oil)).map(p => ({ date: p.date.slice(0, 10), rigs: p.oil! })).sort((a, b) => a.date.localeCompare(b.date))
}

/** Report closest to latest − 7·weeks days, within the tolerance and strictly before the latest report. */
export function weekChange(series: RigObservation[], weeks: number): RigChange {
  const latest = series.at(-1)
  if (!latest) return { weeks, prior: null, change: null }
  const target = Date.parse(latest.date) - weeks * 7 * DAY
  let prior: RigObservation | null = null
  for (const o of series) {
    const gap = Math.abs(Date.parse(o.date) - target)
    if (o.date < latest.date && gap <= TOLERANCE_DAYS * DAY && (!prior || gap < Math.abs(Date.parse(prior.date) - target))) prior = o
  }
  return { weeks, prior, change: prior ? latest.rigs - prior.rigs : null }
}

/** ``calendar``: the backend's Baker Hughes release instants (the baker_hughes source's freshness `publication`). */
export function buildOilRigs(points: RigInput[], now = Date.now(), start = START_DATE, calendar?: ReleaseCalendar | null): OilRigs {
  const series = observations(points)
  const latest = series.at(-1) ?? null
  const window = series.filter(o => o.date >= start)
  return {
    rows: rigChartPoints(window.map(o => ({ date: o.date, value: o.rigs }))).map(p => ({ date: p.date, rigs: p.value })),
    latest,
    changes: CHANGE_WEEKS.map(weeks => weekChange(series, weeks)),
    first: series[0]?.date ?? null,
    status: latest ? releaseStatus('baker_hughes', latest.date, now, calendar) : null
  }
}
