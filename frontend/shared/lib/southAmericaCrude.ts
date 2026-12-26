// South American crude oil exports. Pure arithmetic shared by the server adapter
// (server/southAmericaCrude.ts), the panel and the tests. No data is collected for this view: it reads JODI crude
// exports and the UN Comtrade reporter snapshots that are already stored.
//
// One value per country and month, from the first source tier that has one; tiers are never added together:
//   1. JODI CRUDEOIL / TOTEXPSB in kb/d, as published (JODI's KBD is the monthly volume over calendar days). A JODI
//      zero that lib/globalTrade.ts suspectZero flags (e.g. Venezuela Jul 2025–Mar 2026) is a placeholder, not a value.
//   2. UN Comtrade exports reported by the country itself, HS 270900, partner World, in a native volume unit (m³ or
//      barrels), converted over the calendar days of the month.
//   3. The same Comtrade record's net weight in tonnes × the country's JODI crude conversion factor (bbl/t), over the
//      calendar days of the month. Used only when tier 2 has no volume.
// A country-month with no tier is missing: never zero, never interpolated.

import { daysInMonth, monthlyVolumeToKbd, monthRange, shiftPeriod, suspectZero, type MonthSeries } from './globalTrade.ts'

export type SourceKey = 'jodi' | 'comtrade_volume' | 'comtrade_mass'

export type CountrySpec = { iso2: string; name: string; color: string }

/** The seven named exporters, in stack order (largest first), with fixed per-country colours. */
export const NAMED: CountrySpec[] = [
  { iso2: 'BR', name: 'Brazil', color: '#2ea043' },
  { iso2: 'VE', name: 'Venezuela', color: '#c99a1e' },
  { iso2: 'CO', name: 'Colombia', color: '#3d7fd9' },
  { iso2: 'EC', name: 'Ecuador', color: '#1fa89b' },
  { iso2: 'GY', name: 'Guyana', color: '#e5534b' },
  { iso2: 'AR', name: 'Argentina', color: '#5fa8e0' },
  { iso2: 'PE', name: 'Peru', color: '#d0609c' }
]

/**
 * Others: every other UN M49 South America country that reports to JODI or Comtrade. French Guiana (part of France)
 * and the Falkland Islands publish no crude trade of their own. Trinidad and Tobago is M49 Caribbean and is excluded.
 */
export const OTHERS: CountrySpec & { members: Array<{ iso2: string; name: string }> } = {
  iso2: 'OTHERS',
  name: 'Others',
  color: '#6b7684',
  members: [
    {
      iso2: 'BO',
      name: 'Bolivia'
    },
    {
      iso2: 'CL',
      name: 'Chile'
    },
    {
      iso2: 'PY',
      name: 'Paraguay'
    },
    {
      iso2: 'SR',
      name: 'Suriname'
    },
    {
      iso2: 'UY',
      name: 'Uruguay'
    }
  ]
}

export const SERIES: CountrySpec[] = [...NAMED, OTHERS]
export const ALL_MEMBERS = [...NAMED.map(c => c.iso2), ...OTHERS.members.map(m => m.iso2)]

/**
 * JODI crude conversion factors in barrels per tonne (JODI primary, CRUDEOIL / TOTEXPSB / CONVBBL ÷ 1000), constant
 * for every month 2013-01..2026-08 in the stored extract. Peru's factor changes month to month, so Peru is never
 * converted from mass (its Comtrade records carry m³). Verified against JODI: Brazil Comtrade mass × 7.18 is within
 * 0.5% of JODI kb/d for every month JODI and Comtrade both report from 2025 on.
 */
export const BARRELS_PER_TONNE: Record<string, number> = {
  AR: 7.12, BO: 7.45, BR: 7.18, CL: 6.99, CO: 7.08, EC: 7.0, GY: 7.37, PY: 7.4, SR: 7.37, UY: 5.597, VE: 7.0
}

/**
 * Countries whose Comtrade export records are not used, with the evidence. Guyana's customs records miss most FPSO
 * liftings: Jan 2023 0.5 kb/d and Jan 2026 8 kb/d while JODI reports 825 kb/d for Jan 2026 and production was
 * ~380 kb/d in Jan 2023. Venezuela publishes nothing to Comtrade.
 */
export const COMTRADE_EXCLUDED: Record<string, string> = {
  GY: 'Guyana customs records in Comtrade miss most offshore FPSO liftings (e.g. 0.5 kb/d in Jan 2023, 8 kb/d in Jan 2026 against 825 kb/d in JODI); not used.'
}

export const SOURCE_LABELS: Record<SourceKey, string> = {
  jodi: 'JODI',
  comtrade_volume: 'UN Comtrade (volume)',
  comtrade_mass: 'UN Comtrade (mass × JODI factor)'
}

export const FIRST_PERIOD = '2013-01'

/** A Comtrade exports-to-World record for HS 270900, reduced to the measures used here. */
export type ComtradeExport = {
  /** Native volume and its unit ('m3' or 'bbl'), when the reporter supplied one. */
  volume: { value: number; unit: 'm3' | 'bbl' } | null
  /** Net weight in tonnes, when reported. */
  tonnes: number | null
}

export type Candidate = { kbd: number; source: SourceKey }

/** Comtrade tier 2 or 3 for one record, or null when neither a volume nor a convertible mass is reported. */
export function comtradeCandidate(country: string, period: string, record: ComtradeExport | undefined): Candidate | null {
  if (!record || country in COMTRADE_EXCLUDED) return null
  if (record.volume) {
    const kbd = monthlyVolumeToKbd(record.volume.value, record.volume.unit, period)
    if (kbd != null) return { kbd, source: 'comtrade_volume' }
  }
  const factor = BARRELS_PER_TONNE[country]
  if (record.tonnes != null && Number.isFinite(record.tonnes) && factor) {
    return { kbd: record.tonnes * factor / daysInMonth(period) / 1000, source: 'comtrade_mass' }
  }
  return null
}

/** The first tier with a value for one country and month. JODI placeholder zeros are skipped, not used. */
export function selectValue(country: string, period: string, jodi: MonthSeries | undefined, comtrade: Map<string, ComtradeExport> | undefined): (Candidate & { skippedZero: boolean }) | null {
  const get = (p: string) => jodi?.get(p)?.value ?? null
  const observed = get(period)
  const placeholder = observed === 0 && suspectZero(get, period)
  if (observed != null && !placeholder) return { kbd: observed, source: 'jodi', skippedZero: false }
  const fallback = comtradeCandidate(country, period, comtrade?.get(period))
  return fallback ? { ...fallback, skippedZero: placeholder } : null
}

export type CountryCell = { kbd: number; source: SourceKey } | null

export type MonthRow = {
  period: string
  days: number
  /** One cell per named country (iso2) plus OTHERS; null = not reported by any tier. */
  values: Record<string, CountryCell>
  /** Named countries with no value. 'lag': the month is after the country's newest value; 'gap': it reports later months. */
  missing: Array<{ iso2: string; kind: 'lag' | 'gap' }>
  /** Others members that reported / did not report this month. */
  othersReported: string[]
  othersMissing: string[]
  /** Per Others member that reported (iso2 → kb/d), so comparisons can match members one by one. */
  othersValues: Record<string, number>
  /** Countries whose JODI value is a suspect placeholder zero this month (shown as missing). */
  placeholderZeros: string[]
  /** All seven named exporters have a value. */
  complete: boolean
  /** Sum of every plotted segment (named + Others). Null unless complete. */
  total: number | null
  /** Sum of whatever was reported; a lower bound when incomplete. */
  reportedSum: number
}

export type Inputs = {
  jodi: Map<string, MonthSeries>
  comtrade: Map<string, Map<string, ComtradeExport>>
}

const round = (value: number) => Math.round(value * 1000) / 1000

/** Months from 2013-01 to the newest month in which any named exporter has a value. */
export function buildRows(inputs: Inputs, first = FIRST_PERIOD): MonthRow[] {
  const cells = new Map<string, Map<string, Candidate & { skippedZero: boolean }>>()
  let last: string | null = null
  const candidates = new Set<string>()
  for (const iso2 of ALL_MEMBERS) {
    for (const p of inputs.jodi.get(iso2)?.keys() ?? []) candidates.add(p)
    for (const p of inputs.comtrade.get(iso2)?.keys() ?? []) candidates.add(p)
  }
  const periods = [...candidates].filter(p => p >= first).sort()
  if (!periods.length) return []
  const span = monthRange(first, periods.at(-1)!)
  const placeholders = new Map<string, Set<string>>()
  for (const iso2 of ALL_MEMBERS) {
    const byPeriod = new Map<string, Candidate & { skippedZero: boolean }>()
    const jodi = inputs.jodi.get(iso2)
    const get = (p: string) => jodi?.get(p)?.value ?? null
    for (const period of span) {
      if (get(period) === 0 && suspectZero(get, period)) {
        if (!placeholders.has(period)) placeholders.set(period, new Set())
        placeholders.get(period)!.add(iso2)
      }
      const chosen = selectValue(iso2, period, jodi, inputs.comtrade.get(iso2))
      if (chosen) byPeriod.set(period, chosen)
    }
    cells.set(iso2, byPeriod)
    if (NAMED.some(c => c.iso2 === iso2)) {
      const newest = [...byPeriod.keys()].sort().at(-1) ?? null
      if (newest && (!last || newest > last)) last = newest
    }
  }
  if (!last) return []
  const newestByCountry = new Map(ALL_MEMBERS.map(iso2 => [iso2, [...cells.get(iso2)!.keys()].sort().at(-1) ?? null]))
  return monthRange(first, last).map(period => {
    const values: Record<string, CountryCell> = {}
    const missing: MonthRow['missing'] = []
    let sum = 0
    for (const { iso2 } of NAMED) {
      const cell = cells.get(iso2)!.get(period)
      values[iso2] = cell ? { kbd: round(cell.kbd), source: cell.source } : null
      if (cell) sum += cell.kbd
      else missing.push({ iso2, kind: (newestByCountry.get(iso2) ?? '') < period ? 'lag' : 'gap' })
    }
    const othersReported: string[] = []
    const othersMissing: string[] = []
    const othersValues: Record<string, number> = {}
    let others = 0
    const sources = new Set<SourceKey>()
    for (const { iso2 } of OTHERS.members) {
      const cell = cells.get(iso2)!.get(period)
      if (cell) {
        othersReported.push(iso2)
        othersValues[iso2] = round(cell.kbd)
        others += cell.kbd
        sources.add(cell.source)
      } else othersMissing.push(iso2)
    }
    // Others carries the lowest-precedence source among its members, so a mass conversion is never hidden.
    const othersSource: SourceKey = sources.has('comtrade_mass') ? 'comtrade_mass' : sources.has('comtrade_volume') ? 'comtrade_volume' : 'jodi'
    values[OTHERS.iso2] = othersReported.length ? { kbd: round(others), source: othersSource } : null
    sum += others
    const complete = missing.length === 0
    return {
      period, days: daysInMonth(period), values, missing, othersReported, othersMissing, othersValues,
      placeholderZeros: [...(placeholders.get(period) ?? [])].sort(),
      complete, total: complete ? round(sum) : null, reportedSum: round(sum)
    }
  })
}

export type Change = { from: string; value: number; pct: number | null } | null

/** Change of the regional total against `months` earlier; null unless both months are complete. */
export function totalChange(rows: MonthRow[], period: string, months: number): Change {
  const at = new Map(rows.map(r => [r.period, r]))
  const now = at.get(period)
  const from = shiftPeriod(period, -months)
  const then = at.get(from)
  if (now?.total == null || then?.total == null) return null
  return { from, value: round(now.total - then.total), pct: then.total > 0 ? round((now.total / then.total - 1) * 100) : null }
}

export type Summary = {
  latestComplete: { period: string; total: number; mom: Change; yoy: Change } | null
  latestAvailable: { period: string; reportedSum: number; missing: string[] } | null
  firstPeriod: string | null
  completeMonths: number
  months: number
  /** Per series: newest value, its month and source, and months covered since FIRST_PERIOD. */
  countries: Array<{
    iso2: string;
    name: string;
    latest: {
      period: string;
      kbd: number;
      source: SourceKey
    } | null;
    reported: number;
    sources: Partial<Record<SourceKey, number>>
  }>
}

export function summarize(rows: MonthRow[]): Summary {
  const complete = rows.filter(r => r.complete)
  const lastComplete = complete.at(-1) ?? null
  const lastAny = rows.at(-1) ?? null
  return {
    latestComplete: lastComplete ? {
      period: lastComplete.period,
      total: lastComplete.total!,
      mom: totalChange(
        rows,
        lastComplete.period,
        1
      ),
      yoy: totalChange(
        rows,
        lastComplete.period,
        12
      )
    } : null,
    latestAvailable: lastAny ? { period: lastAny.period, reportedSum: lastAny.reportedSum, missing: lastAny.missing.map(m => m.iso2) } : null,
    firstPeriod: rows[0]?.period ?? null,
    completeMonths: complete.length,
    months: rows.length,
    countries: SERIES.map(({ iso2, name }) => {
      const withValue = rows.filter(r => r.values[iso2])
      const newest = withValue.at(-1)
      const sources: Partial<Record<SourceKey, number>> = {}
      for (const r of withValue) sources[r.values[iso2]!.source] = (sources[r.values[iso2]!.source] ?? 0) + 1
      return { iso2, name, latest: newest ? { period: newest.period, ...newest.values[iso2]! } : null, reported: withValue.length, sources }
    })
  }
}

export const RANGES = ['3Y', '5Y', '10Y', 'ALL'] as const
export type Range = typeof RANGES[number]

export function inRange<T extends { period: string }>(rows: T[], range: Range) {
  const last = rows.at(-1)?.period
  if (!last || range === 'ALL') return rows
  const start = shiftPeriod(last, -(Number(range.replace('Y', '')) * 12 - 1))
  return rows.filter(row => row.period >= start)
}
