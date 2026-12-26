import { LEGS, trailingPercentile, trailingSample, windowPercentile, windowStarts, type LegId, type PositioningView } from './specPositioning.ts'
export { trailingPercentile }
import type { Alignment, MarketPositioning, MarketWeek } from './positioningCategories.ts'
import { levelExtreme } from './positioningAggregates.ts'
import { netDirection, netLevelLabel, weeklyFlow, type WeeklyFlow } from '../../shared/lib/positioningTerms.ts'
import { ordinal as formatOrdinalNumber } from '../../shared/lib/format.ts'

// Weekly change in net positioning on the Speculative Oil Positioning panel ("Weekly change" mode of the managed-money
// chart). Built only from the trader-category weeks of positioningCategories.ts, so the category mapping, contract-size
// parsing, open-interest identity and gap handling are the ones already tested there. Descriptive only: no forecast.
//  - Series: Managed Money and Other Reportables are the official CFTC/ICE disaggregated categories, kept apart.
//    "MM + OTH" is their sum, an analyst aggregate (not an official "speculative" category) and labelled as such.
//    Spread positions (MM, OTH, swap dealers) and non-reportables are reported on their own rows and never folded in:
//    a spread is an equal long and short, so it cannot change net; non-reportables are never classified by trader type.
//  - Views: WTI (NYMEX 067651, plus ICE WTI 067411 when included), Brent (ICE Brent futures) and WTI + Brent. A view sums
//    only like categories within the same report week (Monday–Sunday); a week a needed leg lacks is a gap, never filled.
//  - Units: million barrels (mb) = Σ contracts × each leg's parsed contract size / 1e6. Contracts are reported only when
//    every leg in the view has the same contract size; otherwise contracts of different sizes are not added (null).
//  - Changes: a week's change needs the complete week exactly 7 days earlier; never bridged across a gap.
//  - Decomposition of the net change from reported gross positions (position changes, not observed trades):
//      Δnet = Δlong − Δshort = new longs (Δlong > 0) + long liquidation (Δlong < 0) + short covering (Δshort < 0) + new shorts (Δshort > 0),
//    each signed by its effect on net. Gross positions are net per reporting trader, so a trader moving between
//    categories, or one trader buying while another sells, is invisible: the components are not proven trader flows.
//  - Percentiles: share of weeks strictly below (percentileOf), over the trailing 3-month / 1-year / 5-year window
//    ending at the week described (inclusive; no look-ahead), and only when the window holds at least `min` weeks.
//  - Unusual weeks: a net change below the 5th (above the 95th) percentile value of the weekly net changes
//    in the trailing 5 years (1 year when 5 years are not yet available). A description of size, not a signal.

export type FlowSeriesId = 'mm' | 'oth' | 'mm_oth'
export const FLOW_SERIES: Record<FlowSeriesId, { label: string; short: string; official: boolean; note: string }> = {
  mm: { label: 'Managed money', short: 'MM', official: true, note: 'official category: CTAs, CPOs and identified funds' },
  oth: {
    label: 'Other reportables',
    short: 'OTH',
    official: true,
    note: 'official residual category: reportable traders not in PMPU, swap dealer or managed money'
  },
  mm_oth: { label: 'Managed money + other reportables', short: 'MM + OTH', official: false, note: 'analyst aggregate, not an official category' }
}
export const FLOW_SERIES_IDS: FlowSeriesId[] = ['mm', 'oth', 'mm_oth']

export type WindowId = '3m' | '1y' | '5y'
/** Trailing windows in report weeks, with the minimum number of complete weeks for a percentile (about 90%). */
export const WINDOWS: Array<{ id: WindowId; label: string; weeks: number; min: number }> = [
  { id: '3m', label: '3M', weeks: 13, min: 12 },
  { id: '1y', label: '1Y', weeks: 52, min: 47 },
  { id: '5y', label: '5Y', weeks: 260, min: 234 }
]
export const UNUSUAL_LOW = 5
export const UNUSUAL_HIGH = 95

export type Side = { long: number; short: number; net: number }
export type Components = {
  /** All in million barrels, signed by their effect on net. */
  newLongs: number
  longLiquidation: number
  shortCovering: number
  newShorts: number
  net: number
}
export type Percentiles = Record<WindowId, number | null>
export type Band = { low: number; high: number; window: WindowId; samples: number }
export type Unusual = 'selling' | 'buying' | null

export type SeriesWeek = Side & {
  contracts: { long: number; short: number; net: number } | null
  change: { long: number; short: number; net: number; netContracts: number | null } | null
  components: Components | null
  /** Driver of the net change from the four components (positioningTerms.weeklyFlow). */
  flow: WeeklyFlow
  pct: { net: Percentiles; change: Percentiles; long: Percentiles; short: Percentiles }
  band: Band | null
  unusual: Unusual
}
export type FlowWeek = {
  week: string
  /** Latest position date among the legs, estimated publication (latest leg) and first collection (null if unknown). */
  date: string
  legDates: Partial<Record<LegId, string>>
  release: string
  available: string | null
  series: Record<FlowSeriesId, SeriesWeek>
  /** Spread positions per category (mb) and their weekly change; equal long and short, so no effect on net. */
  spreads: Record<'mm' | 'oth' | 'sd', { level: number; change: number | null }>
  nonreportable: Side & { change: { long: number; short: number; net: number } | null }
  /** Per-market net change of each series, for the WTI + Brent view (otherwise one market). */
  markets: Partial<Record<'wti' | 'brent', Record<FlowSeriesId, { net: number; change: number | null }>>>
}
export type Flows = {
  view: PositioningView
  legs: LegId[]
  /** Contract size shared by every leg, in barrels; null when sizes differ (contracts are then not summed). */
  barrelsPerContract: number | null
  rows: FlowWeek[]
  /** Weeks a needed leg or market lacked (from the category build), newest last. */
  gaps: string[]
  /** For WTI + Brent: a market already published a newer week than the latest combined week. */
  ahead: Array<{ market: 'wti' | 'brent'; week: string; date: string }>
}

const DAY = 86_400_000
const toMs = (date: string) => Date.parse(`${date.slice(0, 10)}T00:00:00Z`)
const shift = (date: string, days: number) => new Date(toMs(date) + days * DAY).toISOString().slice(0, 10)
const finite = (value: number | null | undefined): value is number => typeof value === 'number' && Number.isFinite(value)

/** Signed components of a net change from the change in gross longs and gross shorts (all in the same unit). */
export function decompose(longChange: number, shortChange: number): Components {
  return {
    // `|| 0` turns −0 into 0.
    newLongs: Math.max(longChange, 0) || 0,
    longLiquidation: Math.min(longChange, 0) || 0,
    shortCovering: -Math.min(shortChange, 0) || 0,
    newShorts: -Math.max(shortChange, 0) || 0,
    net: longChange - shortChange
  }
}

/** Linear-interpolated quantile (0–1) of a sample; null for an empty sample. */
export function quantile(values: number[], q: number): number | null {
  if (!values.length) return null
  return quantileSorted([...values].sort((a, b) => a - b), q)
}

/** quantile() of an already ascending, non-empty sample. */
function quantileSorted(sorted: number[], q: number): number {
  const pos = (sorted.length - 1) * q
  const lo = Math.floor(pos)
  const hi = Math.ceil(pos)
  return sorted[lo] + (sorted[hi] - sorted[lo]) * (pos - lo)
}

/** Unusual-change band for row `index`: 5th/95th percentile values over 5 years, else 1 year, else none. */
export function changeBand(weeks: string[], changes: Array<number | null>, index: number): Band | null {
  for (const id of ['5y', '1y'] as const) {
    const w = WINDOWS.find(x => x.id === id)!
    const sample = trailingSample(weeks, changes, index, w.weeks)
    if (sample.length >= w.min) return {
      low: quantile(
        sample,
        UNUSUAL_LOW / 100
      )!,
      high: quantile(
        sample,
        UNUSUAL_HIGH / 100
      )!,
      window: id,
      samples: sample.length
    }
  }
  return null
}

/** Index of the first item of ascending `sorted` that is not below `value`. */
function lowerBound(sorted: number[], value: number) {
  let lo = 0
  let hi = sorted.length
  while (lo < hi) {
    const mid = (lo + hi) >> 1
    if (sorted[mid] < value) lo = mid + 1
    else hi = mid
  }
  return lo
}

/**
 * changeBand for every row at once (rows ascending by week): each trailing window's finite changes are kept sorted as
 * the window slides forward (insert the new week, drop the weeks that left), so no window is copied and re-sorted per row.
 * Same samples and the same quantile arithmetic as changeBand, hence identical bands.
 */
export function changeBands(weeks: string[], changes: Array<number | null>): Array<Band | null> {
  const windows = (['5y', '1y'] as const).map(id => {
    const w = WINDOWS.find(x => x.id === id)!
    return { id, min: w.min, starts: windowStarts(weeks, w.weeks), sorted: [] as number[], first: 0 }
  })
  return weeks.map((_, index) => {
    for (const w of windows) {
      const added = changes[index]
      if (finite(added)) w.sorted.splice(lowerBound(w.sorted, added), 0, added)
      for (; w.first < w.starts[index]; w.first += 1) {
        const dropped = changes[w.first]
        if (finite(dropped)) w.sorted.splice(lowerBound(w.sorted, dropped), 1)
      }
    }
    for (const w of windows) {
      if (w.sorted.length >= w.min) return {
        low: quantileSorted(
          w.sorted,
          UNUSUAL_LOW / 100
        ),
        high: quantileSorted(
          w.sorted,
          UNUSUAL_HIGH / 100
        ),
        window: w.id,
        samples: w.sorted.length
      }
    }
    return null
  })
}

export function unusualChange(change: number | null, band: Band | null): Unusual {
  if (!finite(change) || !band) return null
  if (change < 0 && change < band.low) return 'selling'
  if (change > 0 && change > band.high) return 'buying'
  return null
}

type Base = {
  week: string; date: string; legDates: Partial<Record<LegId, string>>; release: string; available: string | null
  sides: Record<FlowSeriesId, Side>
  spreads: Record<'mm' | 'oth' | 'sd', number>
  nr: Side
  markets: Partial<Record<'wti' | 'brent', Record<FlowSeriesId, number>>>
}

function marketSides(w: MarketWeek): Record<FlowSeriesId, Side> {
  const side = (long: number, short: number): Side => ({ long, short, net: long - short })
  const mm = w.categories.mm
  const oth = w.categories.oth
  return { mm: side(mm.long, mm.short), oth: side(oth.long, oth.short), mm_oth: side(mm.long + oth.long, mm.short + oth.short) }
}
const addSides = (a: Side, b: Side): Side => ({ long: a.long + b.long, short: a.short + b.short, net: a.net + b.net })

function baseFromMarkets(week: string, markets: Array<['wti' | 'brent', MarketWeek]>): Base {
  const sides = markets.map(([, w]) => marketSides(w))
  const sum = (id: FlowSeriesId) => sides.slice(1).reduce((acc, s) => addSides(acc, s[id]), sides[0][id])
  const available = markets.map(([, w]) => w.available)
  return {
    week,
    date: markets.map(([, w]) => w.date).sort().at(-1)!,
    legDates: Object.assign({}, ...markets.map(([, w]) => w.legDates)),
    release: markets.map(([, w]) => w.release).sort().at(-1)!,
    available: available.every(Boolean) ? (available as string[]).sort().at(-1)! : null,
    sides: { mm: sum('mm'), oth: sum('oth'), mm_oth: sum('mm_oth') },
    spreads: {
      mm: markets.reduce((t, [, w]) => t + w.categories.mm.spread, 0),
      oth: markets.reduce((t, [, w]) => t + w.categories.oth.spread, 0),
      sd: markets.reduce((t, [, w]) => t + w.categories.sd.spread, 0)
    },
    nr: markets.reduce<Side>(
      (t, [, w]) => addSides(
        t,
        {
          long: w.nonreportable.long,
          short: w.nonreportable.short,
          net: w.nonreportable.long - w.nonreportable.short
        }
      ),
      {
        long: 0,
        short: 0,
        net: 0
      }
    ),
    markets: Object.fromEntries(markets.map(([m], i) => [m, { mm: sides[i].mm.net, oth: sides[i].oth.net, mm_oth: sides[i].mm_oth.net }]))
  }
}

/** One contract size for every leg of the view, else null (contracts of different sizes are never added). */
export function sharedContractSize(sizes: Array<number | undefined>): number | null {
  if (!sizes.length || sizes.some(s => !finite(s))) return null
  return sizes.every(s => s === sizes[0]) ? sizes[0]! : null
}

/** Weekly net changes, decomposition, percentiles and unusual-week flags for one view. */
export function buildFlows(view: PositioningView, wti: MarketPositioning, brent: MarketPositioning, alignment: Alignment): Flows {
  const legs = view === 'wti' ? wti.legs : view === 'brent' ? brent.legs : [...wti.legs, ...brent.legs]
  const sizes = legs.map(id => (LEGS[id].benchmark === 'wti' ? wti : brent).barrelsPerContract[id])
  const size = sharedContractSize(sizes)
  const base: Base[] = view === 'combined'
    ? alignment.aligned.map(a => baseFromMarkets(a.week, [['wti', a.wti], ['brent', a.brent]]))
    : (view === 'wti' ? wti : brent).rows.map(r => baseFromMarkets(r.week, [[view, r]]))
  const byWeek = new Map(base.map(b => [b.week, b]))
  const prior = base.map(b => byWeek.get(shift(b.week, -7)) ?? null)
  const weeks = base.map(b => b.week)
  // Window starts of the trailing 3M / 1Y / 5Y percentiles, once for every week (windowStarts).
  const starts = Object.fromEntries(WINDOWS.map(w => [w.id, windowStarts(weeks, w.weeks)])) as Record<WindowId, Int32Array>
  const toContracts = (mb: number) => size == null ? null : Math.round(mb * 1e6 / size)

  const series = Object.fromEntries(FLOW_SERIES_IDS.map(id => {
    const changes = base.map((b, i) => prior[i] ? b.sides[id].net - prior[i]!.sides[id].net : null)
    const pick = (k: keyof Side) => base.map(b => b.sides[id][k])
    const nets = pick('net')
    const longs = pick('long')
    const shorts = pick('short')
    // trailingPercentile / changeBand per week, with the windows located once (same samples, same results).
    const pct = (values: Array<number | null>, i: number): Percentiles =>
      Object.fromEntries(WINDOWS.map(w => [w.id, windowPercentile(values, starts[w.id][i], i, w.min)])) as Percentiles
    const bands = changeBands(weeks, changes)
    return [id, base.map((b, i): SeriesWeek => {
      const s = b.sides[id]
      const p = prior[i]?.sides[id]
      const change = p ? { long: s.long - p.long, short: s.short - p.short, net: s.net - p.net } : null
      const band = bands[i]
      const contracts = size == null ? null : { long: toContracts(s.long)!, short: toContracts(s.short)!, net: toContracts(s.long)! - toContracts(s.short)! }
      const prevContracts = p && size != null ? toContracts(p.long)! - toContracts(p.short)! : null
      return {
        ...s,
        contracts,
        change: change ? { ...change, netContracts: contracts && prevContracts != null ? contracts.net - prevContracts : null } : null,
        components: change ? decompose(change.long, change.short) : null,
        flow: change ? weeklyFlow(change.long, change.short, change.net) : 'unknown',
        pct: { net: pct(nets, i), change: pct(changes, i), long: pct(longs, i), short: pct(shorts, i) },
        band,
        unusual: unusualChange(changes[i], band)
      }
    })]
  })) as Record<FlowSeriesId, SeriesWeek[]>

  const rows: FlowWeek[] = base.map((b, i) => {
    const p = prior[i]
    return {
      week: b.week,
      date: b.date,
      legDates: b.legDates,
      release: b.release,
      available: b.available,
      series: Object.fromEntries(FLOW_SERIES_IDS.map(id => [id, series[id][i]])) as Record<FlowSeriesId, SeriesWeek>,
      spreads: Object.fromEntries(([
        'mm',
        'oth',
        'sd'
      ] as const).map(k => [
        k,
        {
          level: b.spreads[k],
          change: p ? b.spreads[k] - p.spreads[k] : null
        }
      ])) as FlowWeek['spreads'],
      nonreportable: { ...b.nr, change: p ? { long: b.nr.long - p.nr.long, short: b.nr.short - p.nr.short, net: b.nr.net - p.nr.net } : null },
      markets: Object.fromEntries(Object.entries(b.markets).map(([m, nets]) => [m, Object.fromEntries(FLOW_SERIES_IDS.map(id => {
        const before = p?.markets[m as 'wti' | 'brent']?.[id]
        return [id, { net: nets![id], change: before == null ? null : nets![id] - before }]
      }))]))
    }
  })

  const gapWeeks = view === 'combined'
    ? [...wti.gaps.map(g => g.week), ...brent.gaps.map(g => g.week), ...alignment.wtiOnly, ...alignment.brentOnly]
    : (view === 'wti' ? wti : brent).gaps.map(g => g.week)
  const lastWeek = rows.at(-1)?.week ?? ''
  const ahead = view !== 'combined' ? [] : ([['wti', wti], ['brent', brent]] as const).flatMap(([m, market]) => {
    const last = market.rows.at(-1)
    return last && last.week > lastWeek ? [{ market: m, week: last.week, date: last.date }] : []
  })
  return { view, legs, barrelsPerContract: size, rows, gaps: [...new Set(gapWeeks)].filter(w => rows.length && w >= rows[0].week).sort(), ahead }
}

/** The most recent earlier week whose net change was at least as large in the same direction; null = none in the data. */
export function largestSince(rows: FlowWeek[], index: number, id: FlowSeriesId): { week: string; date: string; change: number } | null | undefined {
  const change = rows[index]?.series[id].change?.net
  if (!finite(change) || change === 0) return undefined
  for (let i = index - 1; i >= 0; i -= 1) {
    const c = rows[i].series[id].change?.net
    if (finite(c) && (change < 0 ? c <= change : c >= change)) return { week: rows[i].week, date: rows[i].date, change: c }
  }
  return null
}

const mbText = (v: number) => `${Math.abs(v).toFixed(1)} mb`
const signedMb = (v: number) => `${v > 0 ? '+' : v < 0 ? '−' : '±'}${mbText(v)}`
const ordinal = (v: number) => {
  // A value below 100 never rounds up to "100th" (the top of the window is (n − 1)/n).
  return formatOrdinalNumber(Math.min(Math.round(v), v < 100 ? 99 : 100))
}
const share = (part: number, total: number) => total ? `${Math.round(Math.abs(part) / Math.abs(total) * 100)}%` : '—'

/** Report basis of a commentary: futures only, or futures + delta-adjusted options (combined). */
export type FlowReport = 'futures' | 'combined'

/**
 * What drove a net change, in words: falling longs, rising shorts or both (for selling); rising longs, falling shorts or
 * both (for buying). Shares are of the gross movement in the direction of the net change. Every phrase names a change in
 * *reported* gross positions; the trading reading (long liquidation, new shorts, ...) follows in brackets and, for the
 * combined report, is qualified because a delta-adjusted option position changes with price without any trade.
 */
export function driverText(c: Components, report: FlowReport = 'futures'): string {
  if (Math.abs(c.net) < 1e-9) return 'Net was unchanged.'
  const selling = c.net < 0
  const fromLongs = selling ? -c.longLiquidation : c.newLongs
  const fromShorts = selling ? -c.newShorts : c.shortCovering
  const against = selling ? c.newLongs + c.shortCovering : -(c.longLiquidation + c.newShorts)
  const total = fromLongs + fromShorts
  const flow = weeklyFlow(c.newLongs + c.longLiquidation, -(c.shortCovering + c.newShorts), c.net)
  const reading = (text: string) => report === 'combined' ? `consistent with ${text}, not proven` : text
  const lead = selling
    ? flow === 'long_liquidation' ? `Net selling came primarily from falling reported longs (${reading('long liquidation')})`
      : flow === 'new_shorts' ? `Net selling came primarily from rising reported shorts (${reading('new shorts')})`
        : 'Net selling came from both falling reported longs and rising reported shorts'
    : flow === 'longs_added' ? `Net buying came primarily from rising reported longs (${reading('new longs')})`
      : flow === 'short_covering' ? `Net buying came primarily from falling reported shorts (${reading('short covering')})`
        : 'Net buying came from both rising reported longs and falling reported shorts'
  const parts = selling
    ? `falling longs ${signedMb(-fromLongs)} (${share(fromLongs, total)}), rising shorts ${signedMb(-fromShorts)} (${share(fromShorts, total)})`
    : `rising longs ${signedMb(fromLongs)} (${share(fromLongs, total)}), falling shorts ${signedMb(fromShorts)} (${share(fromShorts, total)})`
  const offset = Math.abs(against) >= 0.05 ? `; partly offset by ${selling ? 'rising longs / falling shorts' : 'falling longs / rising shorts'} of ${signedMb(against)}` : ''
  const caveat = report === 'combined'
    ? ' Combined reports count options as delta-adjusted futures equivalents, so part of a change can come from option deltas moving with price rather than from trades.'
    : ''
  return `${lead}: ${parts}${offset}.${caveat}`
}

/**
 * Commentary for one series and week, from reported positions only. Direction comes from the sign of net, level from
 * percentiles; a low percentile of a positive net is "historically low net length", never "net short".
 */
export function flowCommentary(rows: FlowWeek[], index: number, id: FlowSeriesId, viewLabel: string, fmt: (date: string) => string = d => d, report: FlowReport = 'futures'): string[] {
  const row = rows[index]
  if (!row) return []
  const s = row.series[id]
  const name = FLOW_SERIES[id].label
  const out: string[] = []
  if (s.change && s.components) {
    const verb = s.change.net < 0 ? 'reduced their net position' : s.change.net > 0 ? 'increased their net position' : 'left their net position unchanged'
    const contracts = s.change.netContracts != null ? ` (${s.change.netContracts > 0 ? '+' : s.change.netContracts < 0 ? '−' : '±'}${Math.abs(s.change.netContracts).toLocaleString('en-US')} contracts)` : ''
    const since = largestSince(rows, index, id)
    const size = s.unusual ? ` — unusually large ${s.unusual} (beyond the ${s.unusual === 'selling' ? `${UNUSUAL_LOW}th` : `${UNUSUAL_HIGH}th`} percentile of ${s.band!.window.toUpperCase()} weekly changes)` : ''
    const rank = since === undefined ? '' : since === null ? `, the largest weekly ${s.change.net < 0 ? 'decline' : 'increase'} since the series starts (${fmt(rows[0].date)})` : `, the largest weekly ${s.change.net < 0 ? 'decline' : 'increase'} since the week of ${fmt(since.date)}`
    out.push(`${name} (${viewLabel}) ${verb} by ${mbText(s.change.net)}${contracts} in the week to ${fmt(row.date)}${rank}${size}.`)
    if (s.change.net !== 0) out.push(driverText(s.components, report))
  } else {
    out.push(`No complete report exactly one week before ${fmt(row.date)}; the weekly change is not computed.`)
  }
  const levels = WINDOWS.filter(w => s.pct.net[w.id] != null).map(w => `${ordinal(s.pct.net[w.id]!)} percentile of ${w.label}`)
  const direction = netDirection(s.net)
  const level = netLevelLabel(s.net, levelExtreme(s.pct.net['3m'] ?? s.pct.net['1y']))
  const directionText = direction === 'flat' ? 'flat' : `${direction} ${signedMb(s.net)}`
  out.push(`The ${FLOW_SERIES[id].short} position is ${directionText}${levels.length ? `, at the ${levels.join(', ')}` : ''}${level !== 'Normal range' ? ` (${level.toLowerCase()} for the trailing ${s.pct.net['3m'] != null ? '3 months' : 'year'})` : ''}.`)
  const shortPct = s.pct.short['5y'] ?? s.pct.short['1y']
  if (shortPct != null) {
    const win = s.pct.short['5y'] != null ? '5Y' : '1Y'
    const word = shortPct <= 25 ? 'low' : shortPct >= 75 ? 'high' : 'mid-range'
    out.push(`Gross shorts are ${mbText(s.short)}, ${word} for the trailing ${win} (${ordinal(shortPct)} percentile); gross longs ${mbText(s.long)} (${ordinal(s.pct.long[win === '5Y' ? '5y' : '1y']!)} percentile).`)
  }
  return out
}
