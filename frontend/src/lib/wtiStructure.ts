// WTI price vs front futures structure for the Market Pulse chart. This module only aligns published /api/pricing
// series on one date axis; it computes no spread and ranks no contract:
//  - price:   EIA WTI Cushing spot (RWTC), and the CL rank-1 listed settlement (pricing/contracts.py front_history)
//  - spread:  archival EIA M1 − M2 rank spread (pricing/build.py, ends at the archival cutoff) and the listed CL1 − CL2
//             settlement spread (pricing/contracts.py spread_values) with its actual legs and roll flag per date
//  - bars:    CL1 − CL2 from IBKR historical daily bar closes (pricing/futures_history.py published_spread), with CL1
//             and CL2 closes, both contracts, their last trade days and roll flags
// One listed source is shown at a time (bar close or settlement), so settlement and bar-close values never share a
// row; the archival EIA spread stays its own series. Nothing is joined. A date without a valid spread is a gap.

export type PricingPoint = {
  date: string; value: number | null; legs?: Array<string | null>; roll?: boolean
  /** Bar-close series only: CL1 and CL2 closes, last trade days, the front contract before a roll, why a session is empty. */
  m1?: number | null; m2?: number | null; expirations?: Array<string | null>; rolledFrom?: string | null; reason?: string | null
}
/** The fields of a published /api/pricing?series= payload used here. */
export type PricingSeriesPayload = {
  id: string; name: string; unit: string; status: string; latestDate: string | null; archival: boolean
  source?: string; sourceCode?: string; points: PricingPoint[]
}
export const STRUCTURE_SERIES = {
  spot: 'wti_spot', cl1: 'contract_cl1', archival: 'wti_m1_m2', listed: 'contract_cl1_cl2', bars: 'contract_cl1_cl2_bars'
} as const
/** `bars` may be absent (older fixtures, a host without the history job); it then counts as unpublished. */
export type StructureInputs = Record<Exclude<keyof typeof STRUCTURE_SERIES, 'bars'>, PricingSeriesPayload | null> & { bars?: PricingSeriesPayload | null }

/** Which listed CL1 / CL2 series the rows carry: IBKR historical daily bar closes or IBKR final settlements. */
export type ListedSource = 'bars' | 'settlement'
export const LISTED_SOURCE_LABEL: Record<ListedSource, string> = { bars: 'IBKR historical daily bar close', settlement: 'IBKR settlement' }
export const hasBars = (inputs: StructureInputs) => !!inputs.bars?.points.some(p => p.value != null)
/** The bar-close history when it is published, else the settlement series. */
export const preferredListedSource = (inputs: StructureInputs): ListedSource => hasBars(inputs) ? 'bars' : 'settlement'

export type StructureRow = {
  date: string
  spot: number | null
  cl1: number | null
  /** CL2 of the same listed source (bar close only; null for settlements, which publish no CL2 level). */
  cl2?: number | null
  /** Rank-1 contract on this date (null outside listed-contract history). */
  cl1Contract: string | null
  /** EIA M1 − M2 rank spread; EIA publishes no contract identity for it. */
  archivalSpread: number | null
  /** Listed CL1 − CL2 settlement spread; positive = backwardation, negative = contango. */
  listedSpread: number | null
  /** Actual [CL1, CL2] contracts of the listed spread on this date, also when a leg is unpriced. */
  legs: [string | null, string | null] | null
  /** Last trade days of the legs (bar close only). */
  expirations?: [string | null, string | null] | null
  /** The listed front contracts changed since the previous retained session. */
  roll: boolean
  /** Front contract before the roll, as the bar-close series published it. */
  rolledFrom?: string | null
  /** Source of the listed fields on this row; null when the selected source has no point on this date. */
  listedSource?: ListedSource | null
  /** Why the selected listed source has no value on this session, as published. */
  reason?: string | null
  /** Why no spread is shown: a listed session with an unpriced leg, or no observation from either source. */
  missing: 'unpriced' | 'no_observation' | null
}

export const STRUCTURE_RANGES = ['1M', '3M', '6M', '1Y', '3Y'] as const
export type StructureRange = typeof STRUCTURE_RANGES[number]
const RANGE_MONTHS: Record<StructureRange, number> = { '1M': 1, '3M': 3, '6M': 6, '1Y': 12, '3Y': 36 }
/** Share of sessions in the window that must carry a valid spread before the range counts as covered. */
export const MIN_SPREAD_COVERAGE = 0.8

const byDate = (series: PricingSeriesPayload | null) => new Map((series?.points ?? []).map(p => [p.date, p]))

const pair = (values?: Array<string | null>) => values ? [values[0] ?? null, values[1] ?? null] as [string | null, string | null] : null

/**
 * One row per date the spot, archival and selected listed series have, oldest first. Nothing is filled or interpolated.
 * `bars`: CL1, CL2, the spread, legs and rolls all come from the bar-close series. `settlement`: CL1 from contract_cl1
 * and the spread from contract_cl1_cl2, as before. The other listed source contributes neither values nor dates.
 */
export function structureRows(inputs: StructureInputs, source: ListedSource = preferredListedSource(inputs)): StructureRow[] {
  const spot = byDate(inputs.spot), archival = byDate(inputs.archival)
  const bars = source === 'bars' ? byDate(inputs.bars ?? null) : new Map<string, PricingPoint>()
  const cl1 = source === 'settlement' ? byDate(inputs.cl1) : new Map<string, PricingPoint>()
  const listed = source === 'settlement' ? byDate(inputs.listed) : bars
  const dates = [...new Set([spot, cl1, archival, listed].flatMap(m => [...m.keys()]))].sort()
  return dates.map(date => {
    const spread = listed.get(date), front = source === 'bars' ? spread : cl1.get(date)
    const archivalSpread = archival.get(date)?.value ?? null, listedSpread = spread?.value ?? null
    const legs = pair(spread?.legs)
    const bar = source === 'bars' ? spread : undefined
    return {
      date, spot: spot.get(date)?.value ?? null, cl1: (bar ? bar.m1 : front?.value) ?? null, cl2: bar?.m2 ?? null,
      cl1Contract: (bar ? legs?.[0] : front?.legs?.[0] ?? legs?.[0]) ?? null,
      archivalSpread, listedSpread, legs, expirations: pair(bar?.expirations ?? undefined), roll: !!(spread?.roll || front?.roll),
      rolledFrom: bar?.rolledFrom ?? null, listedSource: spread || front ? source : null, reason: spread?.reason ?? null,
      missing: archivalSpread != null || listedSpread != null ? null : spread ? 'unpriced' : 'no_observation'
    }
  })
}

/** First date of a window of `months` calendar months ending at `end` (inclusive of both ends). */
export function rangeStart(end: string, months: number) {
  const [year, month, day] = end.split('-').map(Number)
  const target = new Date(Date.UTC(year, month - 1 - months, 1))
  const last = new Date(Date.UTC(target.getUTCFullYear(), target.getUTCMonth() + 1, 0)).getUTCDate()
  target.setUTCDate(Math.min(day, last))
  return target.toISOString().slice(0, 10)
}

export function windowRows(rows: StructureRow[], range: StructureRange, end = rows.at(-1)?.date) {
  if (!end) return []
  const start = rangeStart(end, RANGE_MONTHS[range])
  return rows.filter(r => r.date > start && r.date <= end)
}

export type SpreadGap = {
  from: string; to: string; sessions: number; kind: 'unpriced' | 'no_observation'
  /** Last row before and first row after the gap (or the gap's own ends at the window edge), for shading the break. */
  x1: string; x2: string
}

/** Contiguous runs of rows without a spread. A run with any unpriced listed session counts as unpriced. */
export function spreadGaps(rows: StructureRow[]): SpreadGap[] {
  const gaps: SpreadGap[] = []
  let start = -1
  rows.forEach((row, i) => {
    if (row.missing && start < 0) start = i
    if (start >= 0 && (!rows[i + 1]?.missing)) {
      if (row.missing) {
        const run = rows.slice(start, i + 1)
        gaps.push({ from: run[0].date, to: row.date, sessions: run.length,
          kind: run.some(r => r.missing === 'unpriced') ? 'unpriced' : 'no_observation',
          x1: rows[Math.max(start - 1, 0)].date, x2: rows[Math.min(i + 1, rows.length - 1)].date })
      }
      start = -1
    }
  })
  return gaps
}

export type RollTransition = { date: string; from: string | null; to: string | null; legs: [string | null, string | null] | null }

/** Roll flags as published (pricing/contracts.py, pricing/futures_history.py), with the contract before and after. */
export function rollTransitions(rows: StructureRow[]): RollTransition[] {
  return rows.flatMap((row, i) => {
    if (!row.roll) return []
    const previous = rows.slice(0, i).reverse().find(r => r.cl1Contract)
    return [{ date: row.date, from: row.rolledFrom ?? previous?.cl1Contract ?? null, to: row.cl1Contract, legs: row.legs }]
  })
}

export type SpreadCoverage = {
  sessions: number; archival: number; listed: number; valid: number; share: number; sufficient: boolean
  first: string | null; last: string | null
}

/** Valid spread observations (archival or the selected listed source) against every session on the shared axis of the window. */
export function spreadCoverage(rows: StructureRow[]): SpreadCoverage {
  const archival = rows.filter(r => r.archivalSpread != null).length, listed = rows.filter(r => r.listedSpread != null).length
  const valid = rows.filter(r => r.missing == null)
  const share = rows.length ? valid.length / rows.length : 0
  return { sessions: rows.length, archival, listed, valid: valid.length, share, sufficient: share >= MIN_SPREAD_COVERAGE,
    first: valid[0]?.date ?? null, last: valid.at(-1)?.date ?? null }
}

export const structureLabel = (value: number | null) =>
  value == null ? null : Math.abs(value) < 1e-9 ? 'flat' : value > 0 ? 'backwardation' : 'contango'
