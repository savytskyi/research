// Global Oil Trade Flows on Market Pulse. Shared by server/globalTrade.ts and the panel, so the
// browser and the API apply the same arithmetic. Nothing here fills a gap: a month without an observation stays null
// and every derived number needs all of its inputs.

export type Obs = { value: number; assessment: number | null }
/** period (YYYY-MM) -> observation; numeric observations only. */
export type MonthSeries = Map<string, Obs>
export type Lookup = (period: string) => number | null

export function periodIndex(period: string) {
  const [year, month] = period.split('-').map(Number)
  return year * 12 + month - 1
}

export function shiftPeriod(period: string, months: number) {
  const index = periodIndex(period) + months
  return `${Math.floor(index / 12)}-${String(index % 12 + 1).padStart(2, '0')}`
}

/** Every calendar month from `start` to `end` inclusive. */
export function monthRange(start: string, end: string) {
  const count = periodIndex(end) - periodIndex(start) + 1
  return Array.from({ length: Math.max(0, count) }, (_, k) => shiftPeriod(start, k))
}

export function daysInMonth(period: string) {
  const [year, month] = period.split('-').map(Number)
  return new Date(Date.UTC(year, month, 0)).getUTCDate()
}

// Unit normalization ------------------------------------------------------------------------------------------------
// JODI volumes are already monthly average rates in kb/d (KBD) and are used as published. Customs quantities arrive
// already normalized to metric tonnes by the canonical bilateral pairs (trade_mirror/bilateral.py).

export const BARRELS_PER_CUBIC_METRE = 1 / 0.158987294928 // 1 bbl = 0.158987294928 m3 exactly
const BARRELS_PER: Record<string, number> = { bbl: 1, kbbl: 1000, m3: BARRELS_PER_CUBIC_METRE, kl: BARRELS_PER_CUBIC_METRE }

/** A monthly volume as a kb/d rate over the calendar month; null for a non-volume unit. */
export function monthlyVolumeToKbd(value: number, unit: string, period: string): number | null {
  const factor = BARRELS_PER[unit.trim().toLowerCase()]
  return factor == null || !Number.isFinite(value) ? null : value * factor / daysInMonth(period) / 1000
}

// Changes --------------------------------------------------------------------------------------------------------------

export type Changes = {
  /** Month on previous month. */
  d1: number | null
  /** Three-month average ending at the month against the three months before it (all six months needed). */
  d3: number | null
  /** Month on the same month a year earlier. */
  d12: number | null
  d12Pct: number | null
}

const average = (values: Array<number | null>) => values.every(v => v != null) ? (values as number[]).reduce((a, b) => a + b, 0) / values.length : null

export function changeAt(get: Lookup, period: string, horizon: 1 | 3 | 12): number | null {
  if (horizon === 3) {
    const now = average([0, -1, -2].map(k => get(shiftPeriod(period, k))))
    const before = average([-3, -4, -5].map(k => get(shiftPeriod(period, k))))
    return now == null || before == null ? null : now - before
  }
  const now = get(period), before = get(shiftPeriod(period, -horizon))
  return now == null || before == null ? null : now - before
}

export function changes(get: Lookup, period: string): Changes {
  const now = get(period), base = get(shiftPeriod(period, -12))
  return {
    d1: changeAt(get, period, 1),
    d3: changeAt(get, period, 3),
    d12: changeAt(get, period, 12),
    // A percentage of a zero or negative base is meaningless.
    d12Pct: now != null && base != null && base > 0 ? (now - base) / base * 100 : null
  }
}

/**
 * Where this month's absolute change sits among the same country's absolute changes of the same horizon over the
 * previous ten years: the share (0-100) that were smaller. Needs at least 36 earlier changes, otherwise null. Changes
 * that touch a suspect zero are left out of the history.
 */
export function changePercentile(get: Lookup, period: string, horizon: 1 | 3 | 12, lookbackMonths = 120, minimum = 36) {
  const current = changeAt(get, period, horizon)
  if (current == null) return null
  const history: number[] = []
  for (let k = 1; k <= lookbackMonths; k += 1) {
    // Changes into or out of a placeholder zero would inflate the history and hide real moves.
    if (touchesSuspectZero(get, shiftPeriod(period, -k))) continue
    const change = changeAt(get, shiftPeriod(period, -k), horizon)
    if (change != null) history.push(Math.abs(change))
  }
  if (history.length < minimum) return null
  return history.filter(value => value < Math.abs(current)).length / history.length * 100
}

/** A change is large when it is bigger than 90% of the country's own changes of that horizon. */
export const LARGE_CHANGE_PERCENTILE = 90

/**
 * A reported zero in a series that otherwise runs above `floor` kb/d: at least six non-zero months in the previous 36
 * with a median at or above the floor. Such zeros are often placeholders (JODI Venezuela reports 0 crude exports and
 * refinery intake for months while producing ~1,100 kb/d), so changes touching them are flagged, not ranked.
 */
export function suspectZero(get: Lookup, period: string, floor = 50) {
  if (get(period) !== 0) return false
  const prior = Array.from({ length: 36 }, (_, k) => get(shiftPeriod(period, -k - 1))).filter((v): v is number => v != null && v > 0).sort((a, b) => a - b)
  return prior.length >= 6 && prior[Math.floor(prior.length / 2)] >= floor
}

/** Months a month's 1M, 3M and 12M changes read; true when any of them is a suspect zero. */
export function touchesSuspectZero(get: Lookup, period: string) {
  return [0, -1, -2, -3, -4, -5, -12].some(k => suspectZero(get, shiftPeriod(period, k)))
}

// Reporting coverage ------------------------------------------------------------------------------------------------

export type ReportingStatus = 'current' | 'lagging' | 'stale' | 'none'

/**
 * The ranking month: the newest month, within the last 24 months of the dataset, whose reporting count is at least
 * 90% of the month before it. That cuts off months only early reporters have filed, while a slow drift in the number
 * of reporters does not push the ranking back. Newer months stay selectable, labelled with their counts, so a ranking
 * never mixes early reporters with countries that have not yet reported.
 */
export function referenceMonth(counts: Map<string, number>, lastPeriod: string, share = 0.9) {
  for (let k = 0; k < 24; k += 1) {
    const period = shiftPeriod(lastPeriod, -k)
    const count = counts.get(period) ?? 0
    if (count > 0 && count >= Math.ceil((counts.get(shiftPeriod(period, -1)) ?? 0) * share)) return period
  }
  return null
}

/** current: reports the month; lagging: latest report within three months before it; stale: older; none: never. */
export function reportingStatus(latest: string | null, month: string): ReportingStatus {
  if (!latest) return 'none'
  if (latest >= month) return 'current'
  return periodIndex(month) - periodIndex(latest) <= 3 ? 'lagging' : 'stale'
}

/** Countries with an observation in every one of the `months` months ending at `month`. */
export function basketMembers(series: Map<string, MonthSeries>, month: string, months = 60) {
  const window = Array.from({ length: months }, (_, k) => shiftPeriod(month, -k))
  return [...series].filter(([, points]) => window.every(period => points.has(period))).map(([code]) => code).sort()
}

/** Sum over the basket for each month; null for any month a member did not report (never partially summed). */
export function basketHistory(series: Map<string, MonthSeries>, members: string[], start: string, end: string) {
  return monthRange(start, end).map(period => {
    let total = 0
    for (const code of members) {
      const value = series.get(code)?.get(period)?.value
      if (value == null) return { period, value: null }
      total += value
    }
    return { period, value: members.length ? total : null }
  })
}

// Bilateral ------------------------------------------------------------------------------------------------------------
// Matching, source precedence and EU-aggregate handling happen once, in the canonical pairs (trade_mirror/bilateral.py).
// Here a pair is only seen from one country and one reporting basis is picked for display.

export type FlowDirection = 'in' | 'out'
export type ReportBasis = 'importer' | 'exporter'
export type BasisMode = 'preferred' | 'importer' | 'exporter'

/** One side of a pair: the importer's or the exporter's own report, `t` metric tonnes. */
export type PairSide = { source: string; reporter: string; t: number; estimated: boolean | null; basis: string }

/** A canonical exporter -> importer -> month pair oriented around the selected country; `cp` is the counterpart. */
export type BilateralPair = {
  dir: FlowDirection
  cp: string
  period: string
  importer: PairSide | null
  exporter: PairSide | null
  preferred: ReportBasis
  /** The aggregate (EU27_2020) that already contains this counterpart in this view and month; never counted. */
  withinAggregate: string | null
}

export type PairRow = BilateralPair & {
  /** The value counted for this counterpart under the basis mode, and which side it came from. */
  used: number | null
  usedBasis: ReportBasis | null
  /** (importer − exporter) / exporter in percent when both sides report. */
  gapPct: number | null
}

function pick(pair: BilateralPair, mode: BasisMode) {
  return mode === 'preferred' ? pair[pair.preferred] : pair[mode]
}

/** One row per counterpart for a month and direction; importer and exporter reports sit side by side, never added. */
export function pairRows(pairs: BilateralPair[], dir: FlowDirection, period: string, mode: BasisMode = 'preferred'): PairRow[] {
  return pairs.filter(pair => pair.dir === dir && pair.period === period).map(pair => {
    const chosen = pick(pair, mode)
    return {
      ...pair,
      used: chosen?.t ?? null,
      usedBasis: chosen ? (chosen === pair.importer ? 'importer' : 'exporter') as ReportBasis : null,
      gapPct: pair.importer && pair.exporter && pair.exporter.t > 0 ? (pair.importer.t - pair.exporter.t) / pair.exporter.t * 100 : null
    }
  }).sort((a, b) => (b.used ?? -1) - (a.used ?? -1))
}

/** Sum of counted counterparts: one basis each, aggregate members excluded. An observed partial flow, never a national total. */
export function identifiedTotal(rows: PairRow[]) {
  const counted = rows.filter(row => row.used != null && !row.withinAggregate)
  return { value: counted.length ? counted.reduce((sum, row) => sum + row.used!, 0) : null, counterparts: counted.length }
}

/** Per month: counterparts reported by both sides, by the importer only and by the exporter only. */
export function mirrorCoverage(pairs: BilateralPair[], dir: FlowDirection) {
  const byMonth = new Map<string, { period: string; both: number; importerOnly: number; exporterOnly: number }>()
  for (const pair of pairs) {
    if (pair.dir !== dir) continue
    const month = byMonth.get(pair.period) ?? { period: pair.period, both: 0, importerOnly: 0, exporterOnly: 0 }
    if (pair.importer && pair.exporter) month.both += 1
    else if (pair.importer) month.importerOnly += 1
    else month.exporterOnly += 1
    byMonth.set(pair.period, month)
  }
  return [...byMonth.values()].sort((a, b) => a.period.localeCompare(b.period))
}

/**
 * Monthly history for the largest counterparts (by counted tonnes over the last 12 observed months) under a basis
 * mode. Months without an observation for a counterpart stay null.
 */
export function counterpartHistory(pairs: BilateralPair[], dir: FlowDirection, mode: BasisMode, top = 6) {
  const periods = [...new Set(pairs.filter(o => o.dir === dir).map(o => o.period))].sort()
  if (!periods.length) return { periods: [], counterparts: [] as string[], rows: [] as Array<Record<string, number | string | null>> }
  const byPeriod = new Map(periods.map(period => [period, pairRows(pairs, dir, period, mode)]))
  const recent = new Set(periods.slice(-12))
  const totals = new Map<string, number>()
  for (const [period, rows] of byPeriod) {
    if (!recent.has(period)) continue
    for (const row of rows) if (row.used != null) totals.set(row.cp, (totals.get(row.cp) ?? 0) + row.used)
  }
  const counterparts = [...totals].sort((a, b) => b[1] - a[1]).slice(0, top).map(([cp]) => cp)
  const all = monthRange(periods[0], periods.at(-1)!)
  const rows = all.map(period => {
    const row: Record<string, number | string | null> = { period }
    const pairsAt = byPeriod.get(period) ?? []
    for (const cp of counterparts) {
      const pair = pairsAt.find(p => p.cp === cp)
      row[cp] = pair?.used ?? null
      row[`${cp}:basis`] = pair?.usedBasis ?? null
    }
    return row
  })
  return { periods: all, counterparts, rows }
}

// History ranges -----------------------------------------------------------------------------------------------------

export const RANGES = ['1Y', '3Y', '5Y', '10Y', 'ALL'] as const
export type HistoryRange = typeof RANGES[number]

/** First month shown for a range ending at `last` (the range covers that many years of months, inclusive). */
export function rangeStart(last: string, range: HistoryRange) {
  if (range === 'ALL') return null
  return shiftPeriod(last, -(Number(range.replace('Y', '')) * 12 - 1))
}

export function inRange<T extends { period: string }>(rows: T[], range: HistoryRange) {
  const last = rows.at(-1)?.period
  const start = last ? rangeStart(last, range) : null
  return start ? rows.filter(row => row.period >= start) : rows
}

/** Jan–Dec rows with one column per year for the newest `years` years that have any value. */
export function seasonalYears(points: Array<{ period: string; value: number | null }>, years = 5) {
  const lookup = new Map(points.filter(p => p.value != null).map(p => [p.period, p.value!]))
  const available = [...new Set([...lookup.keys()].map(p => Number(p.slice(0, 4))))].sort((a, b) => b - a).slice(0, years)
  const rows = Array.from({ length: 12 }, (_, i) => {
    const row: Record<string, number | string | null> = { month: ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][i] }
    for (const year of available) row[String(year)] = lookup.get(`${year}-${String(i + 1).padStart(2, '0')}`) ?? null
    return row
  })
  return { years: available, rows }
}

/** Same-month YoY change for every month that has both values. */
export function yoySeries(points: Array<{ period: string; value: number | null }>) {
  const lookup = new Map(points.filter(p => p.value != null).map(p => [p.period, p.value!]))
  return points.map(p => {
    const base = lookup.get(shiftPeriod(p.period, -12))
    return { period: p.period, value: p.value, yoy: p.value != null && base != null ? p.value - base : null }
  })
}

/** Net imports (imports − exports) for months reporting both flows. */
export function netSeries(imports: Array<{ period: string; value: number | null }>, exports: Array<{ period: string; value: number | null }>) {
  const out = new Map(exports.map(p => [p.period, p.value]))
  return imports.map(p => {
    const e = out.get(p.period)
    return { period: p.period, value: p.value != null && e != null ? p.value - e : null }
  })
}
