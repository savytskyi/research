import { weeklyCot } from '../../shared/lib/cotChanges.ts'
import { barrelsPerContract, LEGS, percentileIn, START_DATE, weekKey, type Benchmark, type LegId } from './specPositioning.ts'
import type { CotPoint } from '../../shared/types/data.ts'

// Trader categories on the Speculative Oil Positioning panel (after Bouchouev, "An Introduction to Market Participants and
// Behavioral Trading in Commodities", 2026): PMPU, swap dealers, managed money and other reportables for WTI and Brent,
// separately and aligned by report week. This module only maps, converts and aligns; it draws no conclusions.
//  - Report: disaggregated, futures only, for every leg (CFTC fut_disagg files; the FutOnly rows of the ICE file).
//  - Markets: WTI = NYMEX WTI 067651 (+ ICE Futures Europe WTI 067411 when included); Brent = ICE Brent futures.
//    Legs of one market are summed within a report week (Monday–Sunday, as in specPositioning.ts).
//  - Barrels: contracts × contract size parsed from each report's Contract_Units. Million barrels (mb) = bbl / 1e6.
//  - Open interest: OI = Σ(long + spread) over the four categories + non-reportable long, and the same on the short
//    side (PMPU reports no spreads). A category's share of OI: long (long + spread) / OI, short (short + spread) / OI,
//    gross (long + short + 2·spread) / (2·OI). The four categories and non-reportables sum to 100% on each side.
//    A week where the identity does not close keeps its positions but shows no shares.
//  - Changes: 1-week and 4-week changes need a complete report exactly 7 or 28 days earlier; never across a gap.
//  - Percentiles: share of weeks strictly below (percentileOf), using only weeks up to the one described. Rolling = the
//    trailing 156 report weeks with at least MIN_ROLLING_WEEKS observations; expanding = every week since START_DATE.
//  - Futures positions are not OTC exposure: a swap dealer's futures position is what remains after netting its swap
//    book internally, so its sign and size say nothing direct about the OTC positions of the dealer or its clients.

export type CategoryId = 'pmpu' | 'sd' | 'mm' | 'oth'
export const CATEGORY_IDS: CategoryId[] = ['pmpu', 'sd', 'mm', 'oth']

/** Colours: the first three slots of the validated dark categorical palette; OTH is neutral and dashed (secondary encoding). */
export const CATEGORIES: Record<CategoryId, { short: string; label: string; color: string; dash?: string; definition: string }> = {
  pmpu: {
    short: 'PMPU',
    label: 'Producers / merchants / processors / users',
    color: '#3987e5',
    definition: 'Entities that predominantly produce, process, pack or handle the physical commodity and hedge that business in futures: producers, refiners, merchants and trading houses, and end users. Not producers only.'
  },
  sd: {
    short: 'SD',
    label: 'Swap dealers',
    color: '#d95926',
    definition: 'Entities that deal mainly in swaps and hedge the residual risk of their swap book in futures. Their clients can be speculators or commercials; the futures position is net of client flows the dealer offsets internally.'
  },
  mm: {
    short: 'MM',
    label: 'Managed money',
    color: '#199e70',
    definition: 'Registered commodity trading advisors and commodity pool operators, and unregistered funds the regulator identifies, trading futures on behalf of clients.'
  },
  oth: {
    short: 'OTH', label: 'Other reportables', color: '#9aa5b4', dash: '5 3',
    definition: 'Every other reportable trader not placed in the three categories above.'
  }
}

export const MARKETS: Record<Benchmark, { label: string; legs: LegId[] }> = {
  wti: { label: 'WTI', legs: ['nymex_wti', 'ice_wti'] },
  brent: { label: 'Brent', legs: ['ice_brent'] }
}

export const ROLLING_WEEKS = 156
export const MIN_ROLLING_WEEKS = 104
export const CORRELATION_WEEKS = 156
export const MIN_CORRELATION_WEEKS = 26
/** First-seen dates further than this after the position date come from a historical backfill, not a live collection. */
export const LIVE_COLLECTION_MAX_DAYS = 7

type Sides = Record<CategoryId, number | null>
export type CategoryPoint = {
  date: string
  openInterest: number | null
  long: Sides
  short: Sides
  /** PMPU has no spread column; it is always 0. */
  spread: Sides
  nonreportableLong: number | null
  nonreportableShort: number | null
  contractUnit?: string | null
  estimatedReleaseDate?: string | null
  availableDate?: string | null
}
export type CategoryLeg = { id: LegId; contractUnit?: string | null; points: CategoryPoint[] }

/** /api/cot point → categories. Producer/merchant → PMPU, swap → SD, managed → MM, other reportable → OTH. */
export function categoryPoint(p: Pick<CotPoint, 'date' | 'openInterest' | 'producerLong' | 'producerShort' | 'swapLong' | 'swapShort' | 'managedLong' | 'managedShort'
  | 'otherLong' | 'otherShort' | 'swapSpread' | 'managedSpread' | 'otherSpread' | 'nonreportableLong' | 'nonreportableShort'> & Record<string, unknown>): CategoryPoint {
  const text = (value: unknown) => typeof value === 'string' && value ? value : null
  return {
    date: p.date,
    openInterest: p.openInterest,
    long: { pmpu: p.producerLong, sd: p.swapLong, mm: p.managedLong, oth: p.otherLong ?? null },
    short: { pmpu: p.producerShort, sd: p.swapShort, mm: p.managedShort, oth: p.otherShort ?? null },
    spread: { pmpu: 0, sd: p.swapSpread ?? null, mm: p.managedSpread ?? null, oth: p.otherSpread ?? null },
    nonreportableLong: p.nonreportableLong ?? null,
    nonreportableShort: p.nonreportableShort ?? null,
    contractUnit: text(p.contractUnit),
    estimatedReleaseDate: text(p.estimatedReleaseDate),
    availableDate: text(p.reportFirstSeenDate === undefined ? p.availableDate : p.reportFirstSeenDate)
  }
}

export type CategoryValues = {
  /** Million barrels. */
  long: number
  short: number
  spread: number
  net: number
  /** Percent of open interest; null when the open-interest identity does not close that week. */
  longShare: number | null
  shortShare: number | null
  grossShare: number | null
  netPctOi: number
}
export type Changes = { net: number | null; long: number | null; short: number | null }
export type CategoryStats = { change1w: Changes; change4w: Changes; pctRolling: number | null; pctAll: number | null; rollingWeeks: number }
export type MarketWeek = {
  week: string
  /** Latest position date among the market's legs that week. */
  date: string
  legDates: Partial<Record<LegId, string>>
  /** Estimated publication (latest leg). */
  release: string
  /** First seen by the collector (latest leg), or null when not stored. */
  available: string | null
  oiMb: number
  categories: Record<CategoryId, CategoryValues>
  nonreportable: { long: number; short: number; longShare: number | null; shortShare: number | null; grossShare: number | null }
  sharesValid: boolean
  stats: Record<CategoryId, CategoryStats>
}
export type Gap = { week: string; reason: string }
export type SignSummary = { weeks: number; netLong: number; netShort: number; recentWeeks: number; recentNetLong: number; recentNetShort: number }
export type LagSummary = { weeks: number; medianDays: number | null; maxDays: number | null }
export type MarketPositioning = {
  market: Benchmark
  legs: LegId[]
  rows: MarketWeek[]
  gaps: Gap[]
  identityBreaks: string[]
  barrelsPerContract: Partial<Record<LegId, number>>
  signs: Record<CategoryId, SignSummary>
  publicationLag: { estimated: LagSummary; firstSeen: LagSummary }
}

const DAY = 86_400_000
const toMs = (date: string) => Date.parse(`${date.slice(0, 10)}T00:00:00Z`)
const ymd = (ms: number) => new Date(ms).toISOString().slice(0, 10)
const shift = (date: string, days: number) => ymd(toMs(date) + days * DAY)
const finite = (value: number | null | undefined): value is number => typeof value === 'number' && Number.isFinite(value)

type LegWeek = {
  date: string; bbl: number; oi: number; long: Record<CategoryId, number>; short: Record<CategoryId, number>; spread: Record<CategoryId, number>
  nrLong: number; nrShort: number; identity: boolean; release: string; available: string | null
}
type LegResult = { weeks: Map<string, LegWeek>; invalid: Map<string, string>; size: number | null }

function legWeeks(leg: CategoryLeg, start: string): LegResult {
  const weeks = new Map<string, LegWeek>()
  const invalid = new Map<string, string>()
  const fallback = barrelsPerContract(leg.contractUnit)
  let size: number | null = null
  const points = weeklyCot(leg.points, leg.id === 'ice_brent').filter(p => p.date >= start).sort((a, b) => a.date.localeCompare(b.date))
  for (const p of points) {
    const label = LEGS[leg.id].label
    const bbl = p.contractUnit ? barrelsPerContract(p.contractUnit) : fallback
    if (bbl == null) throw new Error(`${label}: unreadable contract unit "${p.contractUnit ?? leg.contractUnit ?? ''}" on ${p.date}`)
    if (size != null && bbl !== size) throw new Error(`${label}: contract size changes from ${size} to ${bbl} bbl on ${p.date}`)
    size = bbl
    const key = weekKey(p.date)
    if (weeks.has(key) || invalid.has(key)) throw new Error(`${label}: two reports in the week of ${key}`)
    const missing = [
      ...(!finite(p.openInterest) || p.openInterest <= 0 ? ['open interest'] : []),
      ...CATEGORY_IDS.flatMap(c => [
        ...(!finite(p.long[c]) ? [`${CATEGORIES[c].short} long`] : []),
        ...(!finite(p.short[c]) ? [`${CATEGORIES[c].short} short`] : []),
        ...(!finite(p.spread[c]) ? [`${CATEGORIES[c].short} spread`] : [])
      ]),
      ...(!finite(p.nonreportableLong) || !finite(p.nonreportableShort) ? ['non-reportables'] : [])
    ]
    if (missing.length) {
      invalid.set(key, `${label} ${p.date}: no ${missing.join(', ')}`)
      continue
    }
    const long = Object.fromEntries(CATEGORY_IDS.map(c => [c, p.long[c]!])) as Record<CategoryId, number>
    const short = Object.fromEntries(CATEGORY_IDS.map(c => [c, p.short[c]!])) as Record<CategoryId, number>
    const spread = Object.fromEntries(CATEGORY_IDS.map(c => [c, p.spread[c]!])) as Record<CategoryId, number>
    const spreads = CATEGORY_IDS.reduce((sum, c) => sum + spread[c], 0)
    const longSide = CATEGORY_IDS.reduce((sum, c) => sum + long[c], 0) + spreads + p.nonreportableLong!
    const shortSide = CATEGORY_IDS.reduce((sum, c) => sum + short[c], 0) + spreads + p.nonreportableShort!
    weeks.set(key, {
      date: p.date, bbl, oi: p.openInterest!, long, short, spread, nrLong: p.nonreportableLong!, nrShort: p.nonreportableShort!,
      identity: Math.abs(longSide - p.openInterest!) < 0.5 && Math.abs(shortSide - p.openInterest!) < 0.5,
      release: p.estimatedReleaseDate || shift(p.date, 3),
      available: p.availableDate || null
    })
  }
  return { weeks, invalid, size }
}

// Sums stay in barrels; million barrels and percentages are taken once, so whole-contract inputs give exact outputs.
const share = (bbl: number, oiBbl: number) => bbl * 100 / oiBbl

function combine(week: string, legs: Array<[LegId, LegWeek]>): Omit<MarketWeek, 'stats'> {
  const bbl = (f: (w: LegWeek) => number) => legs.reduce((total, [, w]) => total + f(w) * w.bbl, 0)
  const oi = bbl(w => w.oi)
  const oiMb = oi / 1e6
  const sharesValid = legs.every(([, w]) => w.identity)
  const categories = Object.fromEntries(CATEGORY_IDS.map(c => {
    const long = bbl(w => w.long[c])
    const short = bbl(w => w.short[c])
    const spread = bbl(w => w.spread[c])
    return [c, {
      long: long / 1e6, short: short / 1e6, spread: spread / 1e6, net: (long - short) / 1e6, netPctOi: share(long - short, oi),
      longShare: sharesValid ? share(long + spread, oi) : null,
      shortShare: sharesValid ? share(short + spread, oi) : null,
      grossShare: sharesValid ? share(long + short + 2 * spread, 2 * oi) : null
    }]
  })) as Record<CategoryId, CategoryValues>
  const nrLong = bbl(w => w.nrLong)
  const nrShort = bbl(w => w.nrShort)
  const available = legs.map(([, w]) => w.available)
  return {
    week,
    date: legs.map(([, w]) => w.date).sort().at(-1)!,
    legDates: Object.fromEntries(legs.map(([id, w]) => [id, w.date])),
    release: legs.map(([, w]) => w.release).sort().at(-1)!,
    available: available.every(Boolean) ? (available as string[]).sort().at(-1)! : null,
    oiMb,
    categories,
    nonreportable: {
      long: nrLong / 1e6, short: nrShort / 1e6,
      longShare: sharesValid ? share(nrLong, oi) : null,
      shortShare: sharesValid ? share(nrShort, oi) : null,
      grossShare: sharesValid ? share(nrLong + nrShort, 2 * oi) : null
    },
    sharesValid
  }
}

function withStats(rows: Array<Omit<MarketWeek, 'stats'>>): MarketWeek[] {
  const byWeek = new Map(rows.map(r => [r.week, r]))
  // Rows ascend by week, so the rolling window is the contiguous run rows[first..index]; `first` only moves forward.
  let first = 0
  const nets = Object.fromEntries(CATEGORY_IDS.map(c => [c, rows.map(r => r.categories[c].net)])) as Record<CategoryId, number[]>
  return rows.map((row, index) => {
    const change = (days: number): Record<CategoryId, Changes> => {
      const prior = byWeek.get(shift(row.week, -days))
      return Object.fromEntries(CATEGORY_IDS.map(c => {
        const now = row.categories[c]
        const then = prior?.categories[c]
        return [c, then ? { net: now.net - then.net, long: now.long - then.long, short: now.short - then.short } : { net: null, long: null, short: null }]
      })) as Record<CategoryId, Changes>
    }
    const c1 = change(7)
    const c4 = change(28)
    // Point in time: history ends at this row (rows[0..index]); the rolling window is its weeks after windowStart.
    const windowStart = shift(row.week, -7 * ROLLING_WEEKS)
    while (rows[first].week <= windowStart) first += 1
    const rollingWeeks = index - first + 1
    const stats = Object.fromEntries(CATEGORY_IDS.map(c => {
      const value = row.categories[c].net
      return [c, {
        change1w: c1[c], change4w: c4[c], rollingWeeks,
        pctRolling: rollingWeeks >= MIN_ROLLING_WEEKS ? percentileIn(value, nets[c], first, index) : null,
        pctAll: percentileIn(value, nets[c], 0, index)
      }]
    })) as Record<CategoryId, CategoryStats>
    return { ...row, stats }
  })
}

function trailingWeeks<T extends { week: string }>(rows: T[], weeks: number) {
  const end = rows.at(-1)?.week
  if (!end) return []
  const start = shift(end, -7 * (weeks - 1))
  return rows.filter(r => r.week >= start)
}

function signSummary(rows: MarketWeek[], c: CategoryId): SignSummary {
  const recent = trailingWeeks(rows, 52)
  const count = (list: MarketWeek[], f: (net: number) => boolean) => list.filter(r => f(r.categories[c].net)).length
  return {
    weeks: rows.length,
    netLong: count(
      rows,
      n => n > 0
    ),
    netShort: count(
      rows,
      n => n < 0
    ),
    recentWeeks: recent.length,
    recentNetLong: count(
      recent,
      n => n > 0
    ),
    recentNetShort: count(
      recent,
      n => n < 0
    )
  }
}

function lagSummary(days: number[]): LagSummary {
  if (!days.length) return { weeks: 0, medianDays: null, maxDays: null }
  const sorted = [...days].sort((a, b) => a - b)
  const mid = sorted.length >> 1
  return { weeks: days.length, medianDays: sorted.length % 2 ? sorted[mid] : (sorted[mid - 1] + sorted[mid]) / 2, maxDays: sorted.at(-1)! }
}

/** One market's weekly categories. `legs` may hold legs of other markets; only this market's legs are used. */
export function buildMarket(market: Benchmark, legs: CategoryLeg[], options: { start?: string } = {}): MarketPositioning {
  const start = options.start ?? START_DATE
  const own = legs.filter(leg => MARKETS[market].legs.includes(leg.id))
  const results = new Map(own.map(leg => [leg.id, legWeeks(leg, start)] as const))
  const ids = own.map(leg => leg.id)
  const keys = new Set<string>()
  for (const r of results.values()) for (const key of [...r.weeks.keys(), ...r.invalid.keys()]) keys.add(key)
  const sorted = [...keys].sort()
  const gaps: Gap[] = []
  const complete: Array<Omit<MarketWeek, 'stats'>> = []
  if (sorted.length) {
    // Every calendar report week from the first to the last, so a week no leg reported is a gap too.
    for (let week = sorted[0]; week <= sorted.at(-1)!; week = shift(week, 7)) {
      const reasons: string[] = []
      const present: Array<[LegId, LegWeek]> = []
      for (const id of ids) {
        const r = results.get(id)!
        const w = r.weeks.get(week)
        if (w) present.push([id, w])
        else reasons.push(r.invalid.get(week) ?? `${LEGS[id].label}: no report`)
      }
      if (reasons.length) gaps.push({ week, reason: reasons.join('; ') })
      else complete.push(combine(week, present))
    }
  }
  const rows = withStats(complete)
  const estimated = rows.map(r => (toMs(r.release) - toMs(r.date)) / DAY)
  const firstSeen = rows.flatMap(r => {
    if (!r.available) return []
    const days = (toMs(r.available) - toMs(r.date)) / DAY
    return days >= 0 && days <= LIVE_COLLECTION_MAX_DAYS ? [days] : []
  })
  return {
    market, legs: ids, rows, gaps,
    identityBreaks: rows.filter(r => !r.sharesValid).map(r => r.week),
    barrelsPerContract: Object.fromEntries(ids.flatMap(id => {
      const size = results.get(id)!.size
      return size == null ? [] : [[id, size]]
    })),
    signs: Object.fromEntries(CATEGORY_IDS.map(c => [c, signSummary(rows, c)])) as Record<CategoryId, SignSummary>,
    publicationLag: { estimated: lagSummary(estimated), firstSeen: lagSummary(firstSeen) }
  }
}

export type AlignedWeek = { week: string; wti: MarketWeek; brent: MarketWeek; /** Brent position date minus WTI position date. */ dateGapDays: number }
export type Alignment = {
  aligned: AlignedWeek[]
  wtiOnly: string[]
  brentOnly: string[]
  /** Each market's latest reported week and position date (null without rows), aligned or not. */
  newest: Record<'wti' | 'brent', { week: string; date: string } | null>
  /** Correlation of 1-week net changes over the latest CORRELATION_WEEKS aligned weeks with both changes available. */
  correlation: Record<CategoryId, { r: number | null; n: number }>
}

function pearson(pairs: Array<[number, number]>) {
  const n = pairs.length
  if (n < MIN_CORRELATION_WEEKS) return null
  const mx = pairs.reduce((s, [x]) => s + x, 0) / n
  const my = pairs.reduce((s, [, y]) => s + y, 0) / n
  let sxy = 0, sxx = 0, syy = 0
  for (const [x, y] of pairs) {
    sxy += (x - mx) * (y - my)
    sxx += (x - mx) ** 2
    syy += (y - my) ** 2
  }
  return sxx > 0 && syy > 0 ? sxy / Math.sqrt(sxx * syy) : null
}

/** WTI and Brent paired by report week; a week only one market reported is listed, never paired with another week. */
export function alignMarkets(wti: MarketPositioning, brent: MarketPositioning): Alignment {
  const b = new Map(brent.rows.map(r => [r.week, r]))
  const w = new Map(wti.rows.map(r => [r.week, r]))
  const aligned = wti.rows.filter(r => b.has(r.week)).map(r => {
    const other = b.get(r.week)!
    return { week: r.week, wti: r, brent: other, dateGapDays: (toMs(other.date) - toMs(r.date)) / DAY }
  })
  const recent = trailingWeeks(aligned, CORRELATION_WEEKS)
  const correlation = Object.fromEntries(CATEGORY_IDS.map(c => {
    const pairs = recent.flatMap(a => {
      const x = a.wti.stats[c].change1w.net
      const y = a.brent.stats[c].change1w.net
      return x != null && y != null ? [[x, y] as [number, number]] : []
    })
    return [c, { r: pearson(pairs), n: pairs.length }]
  })) as Alignment['correlation']
  return {
    aligned,
    wtiOnly: wti.rows.filter(r => !b.has(r.week)).map(r => r.week),
    brentOnly: brent.rows.filter(r => !w.has(r.week)).map(r => r.week),
    newest: Object.fromEntries(([['wti', wti], ['brent', brent]] as const).map(([m, market]) => {
      const last = market.rows.at(-1)
      return [m, last ? { week: last.week, date: last.date } : null]
    })) as Alignment['newest'],
    correlation
  }
}

/** Weekly chart rows from `first` to `last` week: a week without a complete report is null, so lines break there. */
export function calendarRows<T>(rows: Array<{ week: string } & T>, first?: string, last?: string): Array<{ week: string; row: ({ week: string } & T) | null }> {
  const byWeek = new Map(rows.map(r => [r.week, r]))
  const from = first ?? rows[0]?.week
  const to = last ?? rows.at(-1)?.week
  const out: Array<{ week: string; row: ({ week: string } & T) | null }> = []
  if (!from || !to) return out
  for (let week = from; week <= to; week = shift(week, 7)) out.push({ week, row: byWeek.get(week) ?? null })
  return out
}
