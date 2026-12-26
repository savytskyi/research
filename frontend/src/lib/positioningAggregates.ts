import { percentileIn, START_DATE, type LegId } from './specPositioning.ts'
import { CATEGORIES, MIN_ROLLING_WEEKS, ROLLING_WEEKS, type Alignment, type CategoryId, type MarketWeek } from './positioningCategories.ts'

// Managed money vs managed money + other reportables, WTI + Brent (Speculative Oil Positioning panel).
// Built only from the aligned trader-category weeks of positioningCategories.ts, so the category
// mapping, contract-size conversion, open-interest identity and gap handling are the ones already tested there.
//  - "mm": the official Managed Money category of the CFTC and ICE disaggregated reports.
//  - "mm_oth": Managed Money + Other Reportables. Neither CFTC nor ICE defines a "speculative" category in the
//    disaggregated report; this sum is an analyst convention, often called "net speculative positioning", shown under
//    its literal composition. Other Reportables is a residual category, not a speculative one by definition.
//  - Excluded: PMPU and swap dealers (commercial/intermediary categories), non-reportables (below the reporting
//    threshold, never classified) and spread positions (equal long and short: they add nothing to net and would only
//    inflate gross long and short).
//  - Units: million barrels = thousand 1,000-bbl contracts. Every leg's contract size is parsed and checked upstream.
//  - Signs: long and short are gross positive quantities; net = long − short. Charts plot short below zero.
//  - Weeks: a WTI + Brent week exists only when both markets have a complete report in the same report week.
//  - Changes need the aligned week exactly 7 (28) days earlier; percentiles use only weeks up to the one described.

export type AggregateId = 'mm' | 'mm_oth'
export const AGGREGATE_IDS: AggregateId[] = ['mm', 'mm_oth']

export const AGGREGATES: Record<AggregateId, { label: string; short: string; categories: CategoryId[]; official: boolean; color: string }> = {
  mm: { label: 'Managed money', short: 'MM', categories: ['mm'], official: true, color: CATEGORIES.mm.color },
  mm_oth: { label: 'Managed money + other reportables', short: 'MM + OTH', categories: ['mm', 'oth'], official: false, color: '#3987e5' }
}

/** Categories deliberately left out of both aggregates, with the reason shown in the UI. */
export const EXCLUDED: Array<{ label: string; reason: string }> = [
  { label: 'Producers / merchants / processors / users (PMPU)', reason: 'commercial hedgers of physical business' },
  { label: 'Swap dealers', reason: 'intermediaries hedging a swap book whose clients can be commercial or speculative; not separable from futures data' },
  { label: 'Non-reportables', reason: 'positions below the reporting threshold; never classified by trader type' },
  {
    label: 'Spread positions (MM, OTH, swap dealers)',
    reason: 'equal long and short by construction: zero effect on net, would only inflate gross long and short'
  }
]

export type Side = { long: number; short: number; net: number }
export type Changes = { long: number | null; short: number | null; net: number | null }
export type AggregateWeekValues = Side & {
  /** Per market, million barrels. */
  wti: Side
  brent: Side
  /** Net as % of WTI + Brent open interest (barrels). */
  netPctOi: number
  change1w: Changes
  change4w: Changes
  /** Point-in-time percentiles of net, long and short. Rolling = trailing ROLLING_WEEKS aligned weeks. */
  pctRolling: { net: number | null; long: number | null; short: number | null }
  pctAll: { net: number | null; long: number | null; short: number | null }
}
export type AggregateWeek = {
  week: string
  /** Position dates of each market (they differ only around holidays). */
  wtiDate: string
  brentDate: string
  /** Latest position date / estimated publication / first collection of the two markets. */
  date: string
  release: string
  available: string | null
  oiMb: number
  values: Record<AggregateId, AggregateWeekValues>
  /** mm_oth − mm: the other-reportables net that separates the two series. */
  gap: { net: number; change1w: number | null; change4w: number | null }
}
export type Aggregates = { rows: AggregateWeek[]; legs: LegId[]; rollingWeeks: number; minRollingWeeks: number; since: string
  /** Markets that already reported a later week than the latest WTI + Brent week (that week waits for the other market). */
  ahead: Array<{ market: 'wti' | 'brent'; week: string; date: string }> }

const DAY = 86_400_000
const toMs = (date: string) => Date.parse(`${date.slice(0, 10)}T00:00:00Z`)
const shift = (date: string, days: number) => new Date(toMs(date) + days * DAY).toISOString().slice(0, 10)

/** Sum of the aggregate's categories in one market week (million barrels). Spreads are not included. */
export function marketSide(week: MarketWeek, id: AggregateId): Side {
  const long = AGGREGATES[id].categories.reduce((sum, c) => sum + week.categories[c].long, 0)
  const short = AGGREGATES[id].categories.reduce((sum, c) => sum + week.categories[c].short, 0)
  return { long, short, net: long - short }
}

const add = (a: Side, b: Side): Side => ({ long: a.long + b.long, short: a.short + b.short, net: a.net + b.net })
const diff = (now: Side, then: Side | undefined): Changes => then ? {
  long: now.long - then.long,
  short: now.short - then.short,
  net: now.net - then.net
} : {
  long: null,
  short: null,
  net: null
}

/** Weekly WTI + Brent aggregates from the aligned trader-category weeks. */
export function buildAggregates(alignment: Alignment, legs: LegId[]): Aggregates {
  const base = alignment.aligned.map(a => {
    const sides = Object.fromEntries(AGGREGATE_IDS.map(id => {
      const wti = marketSide(a.wti, id)
      const brent = marketSide(a.brent, id)
      return [id, { wti, brent, total: add(wti, brent) }]
    })) as Record<AggregateId, { wti: Side; brent: Side; total: Side }>
    const available = [a.wti.available, a.brent.available]
    return {
      week: a.week, wtiDate: a.wti.date, brentDate: a.brent.date,
      date: [a.wti.date, a.brent.date].sort().at(-1)!,
      release: [a.wti.release, a.brent.release].sort().at(-1)!,
      available: available.every(Boolean) ? (available as string[]).sort().at(-1)! : null,
      oiMb: a.wti.oiMb + a.brent.oiMb,
      sides
    }
  })
  const byWeek = new Map(base.map(r => [r.week, r]))
  // Aligned weeks ascend, so the rolling window is the contiguous run base[first..index]; `first` only moves forward.
  let first = 0
  const series = Object.fromEntries(AGGREGATE_IDS.map(id => [id, {
    net: base.map(r => r.sides[id].total.net), long: base.map(r => r.sides[id].total.long), short: base.map(r => r.sides[id].total.short)
  }])) as Record<AggregateId, Record<'net' | 'long' | 'short', number[]>>
  const rows: AggregateWeek[] = base.map((row, index) => {
    const prior1 = byWeek.get(shift(row.week, -7))
    const prior4 = byWeek.get(shift(row.week, -28))
    // Point in time: the history ends at this row (base[0..index]); the rolling window is its weeks after windowStart.
    const windowStart = shift(row.week, -7 * ROLLING_WEEKS)
    while (base[first].week <= windowStart) first += 1
    const rollingWeeks = index - first + 1
    const values = Object.fromEntries(AGGREGATE_IDS.map(id => {
      const total = row.sides[id].total
      const pct = (from: number) => Object.fromEntries(([
        'net',
        'long',
        'short'
      ] as const).map(k => [
        k,
        percentileIn(
          total[k],
          series[id][k],
          from,
          index
        )
      ])) as AggregateWeekValues['pctAll']
      const rollingPct = rollingWeeks >= MIN_ROLLING_WEEKS ? pct(first) : { net: null, long: null, short: null }
      return [id, {
        ...total, wti: row.sides[id].wti, brent: row.sides[id].brent,
        netPctOi: total.net / row.oiMb * 100,
        change1w: diff(total, prior1?.sides[id].total),
        change4w: diff(total, prior4?.sides[id].total),
        pctRolling: rollingPct,
        pctAll: pct(0)
      }]
    })) as Record<AggregateId, AggregateWeekValues>
    const gapNet = values.mm_oth.net - values.mm.net
    const gapChange = (k: 'change1w' | 'change4w') => values.mm_oth[k].net != null && values.mm[k].net != null ? values.mm_oth[k].net! - values.mm[k].net! : null
    return {
      week: row.week, wtiDate: row.wtiDate, brentDate: row.brentDate, date: row.date, release: row.release, available: row.available, oiMb: row.oiMb,
      values, gap: { net: gapNet, change1w: gapChange('change1w'), change4w: gapChange('change4w') }
    }
  })
  const lastWeek = rows.at(-1)?.week ?? ''
  const ahead = (['wti', 'brent'] as const).flatMap(market => {
    const newest = alignment.newest?.[market]
    return newest && newest.week > lastWeek ? [{ market, week: newest.week, date: newest.date }] : []
  })
  return { rows, legs, rollingWeeks: ROLLING_WEEKS, minRollingWeeks: MIN_ROLLING_WEEKS, since: alignment.aligned[0]?.week ?? START_DATE, ahead }
}

/** Extreme of a net percentile: at or above 90 = high, at or below 10 = low (the thresholds used on the COT page). */
export function levelExtreme(percentile: number | null): 'high' | 'low' | null {
  return percentile == null ? null : percentile >= 90 ? 'high' : percentile <= 10 ? 'low' : null
}

const signed = (v: number) => `${v > 0 ? '+' : v < 0 ? '−' : '±'}${Math.abs(v).toFixed(1)} mb`
const movement = (v: number) => Math.abs(v) < 0.05 ? 'was unchanged' : v > 0 ? `rose ${signed(v)}` : `fell ${signed(v)}`

/**
 * Why the two net series moved differently over `horizon`: the MM + OTH net change is exactly the MM change plus the
 * other-reportables change. Descriptive arithmetic only; it says nothing about future prices.
 */
export function divergenceText(row: AggregateWeek, horizon: 'change1w' | 'change4w'): string | null {
  const mm = row.values.mm[horizon].net
  const broad = row.values.mm_oth[horizon].net
  const oth = row.gap[horizon]
  if (mm == null || broad == null || oth == null) return null
  const span = horizon === 'change1w' ? 'over the week' : 'over four weeks'
  const base = `Managed-money net ${movement(mm)} ${span}; other-reportables net ${movement(oth)}, so MM + OTH net ${movement(broad)}.`
  const opposite = Math.abs(mm) >= 0.05 && Math.abs(oth) >= 0.05 && Math.sign(mm) !== Math.sign(oth)
  if (!opposite) return base
  return Math.abs(oth) > Math.abs(mm)
    ? `${base} The other-reportables change more than offset the managed-money change.`
    : `${base} The other-reportables change offset ${Math.round(Math.abs(oth) / Math.abs(mm) * 100)}% of the managed-money change.`
}
