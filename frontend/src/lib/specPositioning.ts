import { weeklyCot } from '../../shared/lib/cotChanges.ts'
import { releaseStatus, type ReleaseCalendars, type ReleaseScheduleId, type ReleaseStatus } from '../../shared/lib/releaseSchedule.ts'

// Speculative Oil Positioning on Market Pulse (CFTC and ICE COT data). Managed-money net
// futures positions from the derived COT histories (/api/cot/wti, /api/cot/brent, /api/cot/wti_ice), expressed in barrels
// and in USD notional. This module only aligns and converts.
//  - Legs: NYMEX WTI (CFTC 067651), ICE Futures Europe WTI (CFTC 067411, optional) and ICE Brent (ICE).
//  - Report (REPORTS): every leg of a view comes from the same report kind, either disaggregated futures-only or the
//    separate futures-and-options combined report (options as delta-adjusted futures equivalents). The combined report
//    already contains the futures positions, so the two are alternatives and are never added together.
//  - Barrels: net contracts × the contract size parsed from each report's Contract_Units (1,000 bbl for all three).
//  - Notional: each leg's barrels × its own benchmark's spot on the position date (EIA RWTC for WTI legs, RBRTE for
//    Brent), else the latest session at most MAX_PRICE_LAG_DAYS before it. Never a later price.
//  - Weeks: legs are paired by report week (Monday–Sunday), so a holiday-shifted Monday report meets the Tuesday one.
//    A view's week needs every leg in that view; otherwise it is listed as incomplete and left empty, never filled.
//  - Statistics use only weeks up to and including the one described (no look-ahead).

export type LegId = 'nymex_wti' | 'ice_wti' | 'ice_brent'
export type Benchmark = 'wti' | 'brent'
export type PositioningView = 'combined' | 'wti' | 'brent'

export const LEGS: Record<LegId, { label: string; cotId: string; code: string; source: 'CFTC' | 'ICE'; benchmark: Benchmark; schedule: ReleaseScheduleId }> = {
  nymex_wti: { label: 'NYMEX WTI', cotId: 'wti', code: 'CFTC 067651', source: 'CFTC', benchmark: 'wti', schedule: 'cftc_cot' },
  ice_wti: { label: 'ICE WTI', cotId: 'wti_ice', code: 'CFTC 067411', source: 'CFTC', benchmark: 'wti', schedule: 'cftc_cot' },
  ice_brent: { label: 'ICE Brent', cotId: 'brent', code: 'ICE Brent Crude Futures', source: 'ICE', benchmark: 'brent', schedule: 'ice_cot' }
}

/** COT report kind. Combined = futures + delta-adjusted options; it already includes the futures-only positions. */
export type CotReport = 'futures' | 'combined'
export const REPORTS: Record<CotReport, { label: string; text: string; sources: string[] }> = {
  futures: { label: 'Futures only', text: 'futures only', sources: ['cftc_cot', 'ice_cot'] },
  combined: { label: 'Futures + Options', text: 'futures + options combined', sources: ['cftc_cot_combined', 'ice_cot'] }
}
export const REPORT_OPTIONS: Array<{ value: CotReport; label: string }> = [
  { value: 'futures', label: REPORTS.futures.label },
  { value: 'combined', label: REPORTS.combined.label }
]
/** /api/cot id of a leg in one report: the combined histories are separate files (`*_fo`), never merged into futures-only. */
export function legCotId(id: LegId, report: CotReport) {
  return report === 'combined' ? `${LEGS[id].cotId}_fo` : LEGS[id].cotId
}
/** Report row a leg is read from, as named by its publisher. */
export function legReport(id: LegId, report: CotReport) {
  if (LEGS[id].source === 'ICE') return report === 'combined' ? 'ICE Brent Crude Futures and Options (Combined rows)' : 'ICE Brent Crude Futures (FutOnly rows)'
  return `${LEGS[id].code} · ${report === 'combined' ? 'Disaggregated Futures-and-Options Combined' : 'Disaggregated Futures Only'}`
}

/**
 * Market coverage: which exchanges' oil contracts a view sums. The benchmark basket is the two benchmark futures
 * (NYMEX WTI + ICE Brent); All Oil Markets adds ICE
 * Futures Europe WTI. Coverage only filters legs; it never changes the report or the trader category.
 */
export type MarketCoverage = 'benchmark' | 'all'
export const COVERAGES: Record<MarketCoverage, { label: string; legs: LegId[]; text: string }> = {
  benchmark: { label: 'WTI + Brent (Benchmark)', legs: ['nymex_wti', 'ice_brent'], text: 'NYMEX WTI + ICE Brent' },
  all: { label: 'All Oil Markets', legs: ['nymex_wti', 'ice_wti', 'ice_brent'], text: 'NYMEX WTI + ICE Brent + ICE WTI' }
}
export const COVERAGE_OPTIONS: Array<{ value: MarketCoverage; label: string }> = [
  { value: 'benchmark', label: COVERAGES.benchmark.label },
  { value: 'all', label: COVERAGES.all.label }
]
/** Default coverage per report: futures only keeps its long-standing all-markets default; combined opens on the benchmark basket. */
export const DEFAULT_COVERAGE: Record<CotReport, MarketCoverage> = { futures: 'all', combined: 'benchmark' }
/** Legs of `available` that a coverage includes, in LEGS order. */
export function coverageLegs(coverage: MarketCoverage, available: LegId[]): LegId[] {
  return COVERAGES[coverage].legs.filter(id => available.includes(id))
}

/**
 * Market split inside the selected coverage. 'combined' (the id is historical) is the whole basket the coverage selector
 * names, so it carries no basket name of its own (Benchmark = NYMEX WTI + ICE Brent in both report modes).
 */
export const VIEWS: Array<{ value: PositioningView; label: string }> = [
  { value: 'combined', label: 'Whole basket' },
  { value: 'wti', label: 'WTI only' },
  { value: 'brent', label: 'Brent only' }
]

/** Legs of a view within a coverage, in LEGS order (WTI only = the WTI legs of that coverage). */
export function basketLegs(coverage: MarketCoverage, view: PositioningView): LegId[] {
  return COVERAGES[coverage].legs.filter(id => view === 'combined' || LEGS[id].benchmark === view)
}

/**
 * Names of the displayed basket for titles, captions and tooltips: `label` is the selector wording
 * ("WTI + Brent (Benchmark)", "All Oil Markets", "WTI only", "Brent only"), `legs` the exact contracts
 * ("NYMEX WTI + ICE Brent") and `full` both together. Every heading of the panel uses this one function.
 */
export function basketName(coverage: MarketCoverage, view: PositioningView, available?: LegId[]) {
  const legs = basketLegs(coverage, view).filter(id => !available || available.includes(id))
  const legText = legs.map(id => LEGS[id].label).join(' + ')
  const label = view === 'combined' ? COVERAGES[coverage].label : VIEWS.find(v => v.value === view)!.label
  return { label, legs: legText, full: `${label} · ${legText}`, ids: legs }
}

/** Panel selectors kept in the URL, so both pages open the same selection from one link. Defaults are omitted. */
export type PanelState = { report: CotReport; coverage: MarketCoverage; view: PositioningView; mode: 'level' | 'change' }
export const PANEL_PARAMS = { report: 'report', coverage: 'coverage', view: 'market', mode: 'chart' } as const

export function readPanelState(params: URLSearchParams): PanelState {
  const report: CotReport = params.get(PANEL_PARAMS.report) === 'combined' ? 'combined' : 'futures'
  const rawCoverage = params.get(PANEL_PARAMS.coverage)
  const coverage: MarketCoverage = rawCoverage === 'benchmark' || rawCoverage === 'all' ? rawCoverage : DEFAULT_COVERAGE[report]
  const rawView = params.get(PANEL_PARAMS.view)
  const view: PositioningView = rawView === 'wti' || rawView === 'brent' ? rawView : 'combined'
  const mode = params.get(PANEL_PARAMS.mode) === 'change' ? 'change' : 'level'
  return { report, coverage, view, mode }
}

/** ``params`` with ``next`` applied. Changing the report resets coverage to that report's default. */
export function writePanelState(params: URLSearchParams, current: PanelState, next: Partial<PanelState>): URLSearchParams {
  const out = new URLSearchParams(params)
  const state = { ...current, ...next }
  if (next.report && next.report !== current.report && !next.coverage) state.coverage = DEFAULT_COVERAGE[state.report]
  const set = (key: string, value: string, fallback: string) => {
    if (value === fallback) out.delete(key)
    else out.set(key, value)
  }
  set(PANEL_PARAMS.report, state.report, 'futures')
  set(PANEL_PARAMS.coverage, state.coverage, DEFAULT_COVERAGE[state.report])
  set(PANEL_PARAMS.view, state.view, 'combined')
  set(PANEL_PARAMS.mode, state.mode, 'level')
  return out
}

/** Section anchor of the panel on both pages (Market Pulse and the COT overview). */
export const POSITIONING_ANCHOR = 'speculative-oil-positioning'
export const COT_OVERVIEW_PATH = '/cot'
/** Link to the aggregate panel on the COT overview, keeping the report the reader has selected. */
export function positioningLink(report: CotReport = 'futures') {
  return `${COT_OVERVIEW_PATH}${report === 'combined' ? '?report=combined' : ''}#${POSITIONING_ANCHOR}`
}

export const START_DATE = '2011-01-01'
export const MAX_PRICE_LAG_DAYS = 5
/** Dark green for barrels (as on the other Market Pulse inventory panels) and a blue for USD; validated on the #10161f surface. */
export const BARRELS_COLOR = '#2ea043'
export const NOTIONAL_COLOR = '#3b87d9'

export type LegPoint = {
  date: string;
  managedNet: number | null;
  openInterest: number | null;
  contractUnit?: string | null;
  estimatedReleaseDate?: string | null
}
export type LegInput = { id: LegId; contractUnit?: string | null; points: LegPoint[] }
export type PricePoint = { date: string; value?: number | null }

export type LegWeek = { date: string; net: number; barrels: number; oiBarrels: number | null; price: number | null; priceDate: string | null; release: string }
/** One leg's contribution to a complete week: net barrels and the benchmark spot that values them. */
export type LegValue = { id: LegId; date: string; barrels: number; price: number | null; priceDate: string | null }
export type PositioningRow = {
  week: string
  /** Latest position date among the view's legs that week. */
  date: string
  release: string | null
  mb: number | null
  usdBn: number | null
  pctOi: number | null
  missing: LegId[]
  /** Per leg, for complete weeks (empty otherwise). */
  legs?: LegValue[]
}

/**
 * Weekly change of mark-to-market net notional split into a position effect and a price effect, summed over legs:
 *   total    = Σ (B₁·P₁ − B₀·P₀)
 *   position = Σ (B₁ − B₀)·P₀    change in net barrels valued at the previous week's price
 *   price    = Σ B₁·(P₁ − P₀)    change in price applied to this week's net barrels
 * position + price = total exactly (no interaction term left over, nothing counted twice). USD billions.
 * Not money withdrawn, capital flow or the value of trades: it revalues a net exposure.
 */
export type NotionalChange = {
  total: number; position: number; price: number
  legs: Array<{ id: LegId; barrels: [number, number]; price: [number, number]; priceDate: [string | null, string | null] }>
}
export function notionalChange(previous: PositioningRow | null, latest: PositioningRow | null): NotionalChange | null {
  if (!previous?.legs?.length || !latest?.legs?.length) return null
  const before = new Map(previous.legs.map(l => [l.id, l]))
  if (latest.legs.length !== before.size) return null
  let position = 0, price = 0
  const legs: NotionalChange['legs'] = []
  for (const now of latest.legs) {
    const then = before.get(now.id)
    if (!then || now.price == null || then.price == null) return null
    position += (now.barrels - then.barrels) * then.price
    price += now.barrels * (now.price - then.price)
    legs.push({ id: now.id, barrels: [then.barrels, now.barrels], price: [then.price, now.price], priceDate: [then.priceDate, now.priceDate] })
  }
  return { total: (position + price) / 1e9, position: position / 1e9, price: price / 1e9, legs }
}
export type LegCoverage = {
  id: LegId;
  first: string | null;
  last: string | null;
  weeks: number;
  barrelsPerContract: number | null;
  units: string[];
  shifted: string[];
  status: ReleaseStatus | null
}
export type ViewStats = {
  latest: PositioningRow | null
  change: number | null
  /** Change in mark-to-market net notional (USD bn); `notional` splits it into position and price effects. */
  changeUsd: number | null
  notional: NotionalChange | null
  previous: PositioningRow | null
  percentileAll: number | null
  percentile5y: number | null
  /** Trailing 13 / 52 report weeks (at least 12 / 47 complete weeks), point in time. */
  percentile3m: number | null
  percentile1y: number | null
  samples: number
  peak: PositioningRow | null
  trough: PositioningRow | null
  /** Legs that already published a newer week than `latest` (that week waits for the other legs). */
  ahead: Array<{ id: LegId; date: string }>
  incompleteWeeks: string[]
  noPriceWeeks: string[]
}
export type Positioning = { legs: LegId[]; coverage: LegCoverage[]; rows: Record<PositioningView, PositioningRow[]>; stats: Record<PositioningView, ViewStats> }

const DAY = 86_400_000
const toMs = (date: string) => Date.parse(`${date.slice(0, 10)}T00:00:00Z`)
const ymd = (ms: number) => new Date(ms).toISOString().slice(0, 10)
const finite = (value: number | null | undefined): value is number => typeof value === 'number' && Number.isFinite(value)

/** Contract size in barrels from a COT Contract_Units text, e.g. "(CONTRACTS OF 1,000 BARRELS)" → 1000. */
export function barrelsPerContract(unit: string | null | undefined): number | null {
  const match = /([\d,]+)\s*(?:US\s+)?barrels/i.exec(unit ?? '')
  const value = match ? Number(match[1].replace(/,/g, '')) : NaN
  return Number.isFinite(value) && value > 0 ? value : null
}

/** Tuesday of the Monday–Sunday week holding `date`: the nominal COT position date of that report week. */
export function weekKey(date: string) {
  const ms = toMs(date)
  const weekday = (new Date(ms).getUTCDay() + 6) % 7
  return ymd(ms - weekday * DAY + DAY)
}

/** Share of `history` strictly below `value`, 0–100 (the definition used by lib/stats `percentile`). */
export function percentileOf(value: number, history: number[]) {
  return history.length ? history.filter(item => item < value).length / history.length * 100 : null
}

/**
 * Point-in-time percentile of `values[index]` among the values whose week lies in the trailing `windowWeeks` report
 * weeks ending at `weeks[index]` (inclusive; `weeks` ascending). Nulls are skipped; null when fewer than `min` remain.
 */
export function trailingPercentile(weeks: string[], values: Array<number | null>, index: number, windowWeeks: number, min: number): number | null {
  const value = values[index]
  if (!finite(value)) return null
  // Same count as percentileOf(value, trailingSample(...)), without building the sample (called for every week).
  const start = ymd(toMs(weeks[index]) - 7 * windowWeeks * DAY)
  let samples = 0
  let below = 0
  for (let i = index; i >= 0 && weeks[i] > start; i -= 1) {
    const item = values[i]
    if (!finite(item)) continue
    samples += 1
    if (item < value) below += 1
  }
  return samples >= min && samples ? below / samples * 100 : null
}

/** percentileOf(value, values.slice(from, to + 1)) without copying: share strictly below, 0–100 (null when empty). */
export function percentileIn(value: number, values: ArrayLike<number>, from: number, to: number): number | null {
  const samples = to - from + 1
  if (samples <= 0) return null
  let below = 0
  for (let i = from; i <= to; i += 1) if (values[i] < value) below += 1
  return below / samples * 100
}

/**
 * For ascending `weeks`, the first index of each week's trailing window of `windowWeeks` report weeks (the run that
 * trailingSample walks: weeks after `week − 7·windowWeeks days`, up to and including the week). Window starts only move
 * forward, so all of them take one pass.
 */
export function windowStarts(weeks: string[], windowWeeks: number): Int32Array {
  const out = new Int32Array(weeks.length)
  let first = 0
  for (let index = 0; index < weeks.length; index += 1) {
    const start = ymd(toMs(weeks[index]) - 7 * windowWeeks * DAY)
    while (weeks[first] <= start) first += 1
    out[index] = first
  }
  return out
}

/** trailingPercentile with the window start precomputed (windowStarts): the same count over values[from..index]. */
export function windowPercentile(values: Array<number | null>, from: number, index: number, min: number): number | null {
  const value = values[index]
  if (!finite(value)) return null
  let samples = 0
  let below = 0
  for (let i = from; i <= index; i += 1) {
    const item = values[i]
    if (!finite(item)) continue
    samples += 1
    if (item < value) below += 1
  }
  return samples >= min && samples ? below / samples * 100 : null
}

/** Finite values whose week lies in the trailing window ending at `weeks[index]` (inclusive). */
export function trailingSample(weeks: string[], values: Array<number | null>, index: number, windowWeeks: number): number[] {
  const start = ymd(toMs(weeks[index]) - 7 * windowWeeks * DAY)
  const out: number[] = []
  for (let i = index; i >= 0 && weeks[i] > start; i -= 1) if (finite(values[i])) out.push(values[i]!)
  return out
}

/** The latest price on or before `date`, at most `maxLagDays` earlier. */
export function priceAt(prices: PricePoint[], date: string, maxLagDays = MAX_PRICE_LAG_DAYS) {
  let lo = 0
  let hi = prices.length - 1
  let found = -1
  while (lo <= hi) {
    const mid = (lo + hi) >> 1
    if (prices[mid].date <= date) {
      found = mid
      lo = mid + 1
    } else hi = mid - 1
  }
  for (let i = found; i >= 0; i -= 1) {
    const point = prices[i]
    if ((toMs(date) - toMs(point.date)) / DAY > maxLagDays) break
    if (finite(point.value)) return { price: point.value, date: point.date }
  }
  return null
}

type LegWeeks = { weeks: Map<string, LegWeek>; coverage: LegCoverage }

function legWeeks(leg: LegInput, prices: PricePoint[], start: string, now: number, calendars: ReleaseCalendars = {}): LegWeeks {
  const weeks = new Map<string, LegWeek>()
  const units = new Set<string>()
  const shifted: string[] = []
  const fallback = barrelsPerContract(leg.contractUnit)
  let size: number | null = null
  const points = weeklyCot(leg.points, leg.id === 'ice_brent').filter(p => p.date >= start).sort((a, b) => a.date.localeCompare(b.date))
  for (const point of points) {
    const unit = point.contractUnit ?? leg.contractUnit ?? ''
    units.add(unit)
    const bbl = point.contractUnit ? barrelsPerContract(point.contractUnit) : fallback
    if (bbl == null) throw new Error(`${LEGS[leg.id].label}: unreadable contract unit "${unit}" on ${point.date}`)
    if (size != null && bbl !== size) throw new Error(`${LEGS[leg.id].label}: contract size changes from ${size} to ${bbl} bbl on ${point.date}`)
    size = bbl
    if (!finite(point.managedNet)) continue
    const key = weekKey(point.date)
    if (weeks.has(key)) throw new Error(`${LEGS[leg.id].label}: two reports in the week of ${key}`)
    if (key !== point.date && (point.date < '2026-12-14' || new Date(point.date).getUTCDay() !== 3)) shifted.push(point.date)
    const price = priceAt(prices, point.date)
    weeks.set(key, {
      date: point.date,
      net: point.managedNet,
      barrels: point.managedNet * bbl,
      oiBarrels: finite(point.openInterest) && point.openInterest > 0 ? point.openInterest * bbl : null,
      price: price?.price ?? null,
      priceDate: price?.date ?? null,
      release: point.estimatedReleaseDate || ymd(toMs(point.date) + 3 * DAY)
    })
  }
  const dates = [...weeks.values()].map(w => w.date)
  const last = leg.points.map(p => p.date).sort().at(-1) ?? null
  return {
    weeks,
    coverage: { id: leg.id, first: dates[0] ?? null, last, weeks: dates.length, barrelsPerContract: size, units: [...units].filter(Boolean), shifted,
      status: last ? releaseStatus(LEGS[leg.id].schedule, last, now, calendars[LEGS[leg.id].schedule]) : null }
  }
}

function viewLegs(view: PositioningView, legs: LegId[]) {
  return legs.filter(id => view === 'combined' || LEGS[id].benchmark === view)
}

function viewRows(view: LegId[], all: Map<LegId, LegWeeks>): PositioningRow[] {
  const keys = new Set<string>()
  for (const id of view) for (const key of all.get(id)!.weeks.keys()) keys.add(key)
  return [...keys].sort().map(week => {
    const present = view.map(id => [id, all.get(id)!.weeks.get(week)] as const)
    const missing = present.filter(([, w]) => !w).map(([id]) => id)
    const legs = present.flatMap(([, w]) => w ? [w] : [])
    const date = legs.map(w => w.date).sort().at(-1)!
    if (missing.length) return { week, date, release: null, mb: null, usdBn: null, pctOi: null, missing }
    const barrels = legs.reduce((sum, w) => sum + w.barrels, 0)
    const oi = legs.every(w => w.oiBarrels != null) ? legs.reduce((sum, w) => sum + w.oiBarrels!, 0) : null
    const usd = legs.every(w => w.price != null) ? legs.reduce((sum, w) => sum + w.barrels * w.price!, 0) : null
    return {
      week, date, release: legs.map(w => w.release).sort().at(-1)!, missing,
      mb: barrels / 1e6, usdBn: usd == null ? null : usd / 1e9, pctOi: oi ? barrels / oi * 100 : null,
      legs: present.map(([id, w]) => ({ id, date: w!.date, barrels: w!.barrels, price: w!.price, priceDate: w!.priceDate }))
    }
  })
}

function viewStats(view: LegId[], rows: PositioningRow[], all: Map<LegId, LegWeeks>): ViewStats {
  const complete = rows.filter(r => r.mb != null)
  const latest = complete.at(-1) ?? null
  const index = latest ? rows.indexOf(latest) : -1
  // Point in time: the history for a percentile ends at the observation it describes.
  const history = complete.map(r => r.mb!)
  const prior = index > 0 ? rows[index - 1] : null
  const previous = prior && prior.mb != null && toMs(latest!.week) - toMs(prior.week) === 7 * DAY ? prior : null
  const fiveYears = latest ? ymd(toMs(latest.week) - Math.round(5 * 365.25) * DAY) : ''
  const pick = (better: (a: number, b: number) => boolean) =>
    complete.reduce<PositioningRow | null>((best, r) => !best || better(r.mb!, best.mb!) ? r : best, null)
  return {
    latest,
    previous,
    change: latest && previous ? latest.mb! - previous.mb! : null,
    changeUsd: latest?.usdBn != null && previous?.usdBn != null ? latest.usdBn - previous.usdBn : null,
    notional: notionalChange(previous, latest),
    percentileAll: latest ? percentileOf(latest.mb!, history) : null,
    percentile5y: latest ? percentileOf(latest.mb!, complete.filter(r => r.week > fiveYears).map(r => r.mb!)) : null,
    percentile3m: latest ? trailingPercentile(rows.map(r => r.week), rows.map(r => r.mb), index, 13, 12) : null,
    percentile1y: latest ? trailingPercentile(rows.map(r => r.week), rows.map(r => r.mb), index, 52, 47) : null,
    samples: history.length,
    peak: pick((a, b) => a > b),
    trough: pick((a, b) => a < b),
    ahead: latest ? view.flatMap(id => {
      const last = all.get(id)!.coverage.last
      return last && weekKey(last) > latest.week ? [{ id, date: last }] : []
    }) : [],
    incompleteWeeks: rows.filter(r => r.missing.length).map(r => r.week),
    noPriceWeeks: complete.filter(r => r.usdBn == null).map(r => r.week)
  }
}

/** Weekly managed-money net length per view, in million barrels and USD billions. */
/** ``options.calendars``: the backend's holiday-aware release instants (lib/releaseSchedule.ts releaseCalendars). */
export function buildPositioning(legs: LegInput[], prices: Record<Benchmark, PricePoint[]>, options: {
  start?: string;
  now?: number;
  calendars?: ReleaseCalendars
} = {}): Positioning {
  const start = options.start ?? START_DATE
  const now = options.now ?? Date.now()
  const sorted = { wti: [...prices.wti].sort((a, b) => a.date.localeCompare(b.date)), brent: [...prices.brent].sort((a, b) => a.date.localeCompare(b.date)) }
  const all = new Map(legs.map(leg => [leg.id, legWeeks(leg, sorted[LEGS[leg.id].benchmark], start, now, options.calendars)] as const))
  const ids = legs.map(leg => leg.id)
  const rows = {} as Record<PositioningView, PositioningRow[]>
  const stats = {} as Record<PositioningView, ViewStats>
  for (const { value } of VIEWS) {
    const view = viewLegs(value, ids)
    rows[value] = view.length ? viewRows(view, all) : []
    stats[value] = viewStats(view, rows[value], all)
  }
  return { legs: ids, coverage: ids.map(id => all.get(id)!.coverage), rows, stats }
}

/** Plotted rows: incomplete weeks stay as gaps (null), so lines break there instead of bridging. */
export function chartRows(rows: PositioningRow[]) {
  return rows.map(r => ({ week: r.week, date: r.date, mb: r.mb, usdBn: r.usdBn, pctOi: r.pctOi, release: r.release }))
}

/** Axis domain rounded outward to `step`, always including zero. */
export function axisDomain(values: Array<number | null>, step: number): [number, number] {
  const finiteValues = values.filter(finite)
  const lo = Math.min(0, ...finiteValues)
  const hi = Math.max(0, ...finiteValues)
  return [Math.floor(lo / step) * step, Math.ceil(hi / step) * step || step]
}

/** Both axes with zero at the same height: the axis with the smaller negative share is extended downward. */
export function alignedDomains(left: [number, number], right: [number, number]): { left: [number, number]; right: [number, number] } {
  const share = ([lo, hi]: [number, number]) => -lo / (hi - lo)
  const target = Math.max(share(left), share(right))
  const extend = ([lo, hi]: [number, number]): [number, number] => share([lo, hi]) >= target ? [lo, hi] : [-(target * hi) / (1 - target), hi]
  return { left: extend(left), right: extend(right) }
}

/** config/data_sources.json id whose collector supplies a leg in one report (ICE Brent combined rows come from the ICE file). */
export function legSource(id: LegId, report: CotReport): string {
  if (LEGS[id].source === 'ICE') return 'ice_cot'
  return report === 'combined' ? 'cftc_cot_combined' : 'cftc_cot'
}

type FreshnessSource = {
  last_updated: string | null
  publication: { next_expected?: string | null } | null
  collection: { last_success: string | null }
}
export type LegFreshness = {
  id: LegId; source: string
  /** Latest position (report) date of the leg. */
  positions: string | null
  /** When our system first obtained that observation (date), and the collector's download time stored with it. */
  firstCollected: string | null
  downloadedAt: string | null
  /** Last successful run of the leg's collector and the publisher's next expected release (registry). */
  lastSuccess: string | null
  nextExpected: string | null
}
type LegPoints = { points: Array<{ date: string; availableDate?: unknown; reportFirstSeenDate?: unknown; downloadedAt?: unknown }> }
const text = (value: unknown) => typeof value === 'string' && value ? value : null

/**
 * The freshness line's "Updated" when its primary leg is ICE Brent in the combined report. The registry entry ice_cot dates
 * changes of the ICE futures-only file (brent_ice.csv); the combined rows (brent_ice_fo.csv) are written by the same
 * collector but have their own record: each week's first-seen download time, kept across runs. The newest week's value is
 * when this system last stored new combined data. Undefined (registry value used) in every other case or when unknown.
 */
export function combinedIceUpdated(ids: LegId[], report: CotReport, legs: Partial<Record<LegId, LegPoints>>): string | undefined {
  const primary = ids[0]
  if (report !== 'combined' || !primary || legSource(primary, report) !== 'ice_cot') return undefined
  return text(legs[primary]?.points.at(-1)?.downloadedAt) ?? undefined
}

/**
 * Freshness of every leg of a basket, read from the legs' own rows and from the registry entry of each leg's collector.
 * Nothing is estimated: a value the data or registry does not hold stays null. `notes` names a leg that is missing or
 * reports an older week than the others.
 */
export function basketFreshness(ids: LegId[], report: CotReport, legs: Partial<Record<LegId, LegPoints>>, sources: Record<string, FreshnessSource> | null | undefined) {
  const rows: LegFreshness[] = ids.map(id => {
    const last = legs[id]?.points.at(-1)
    const source = legSource(id, report)
    const registry = sources?.[source]
    return {
      id, source, positions: last?.date ?? null,
      firstCollected: text(last?.reportFirstSeenDate === undefined ? last?.availableDate : last.reportFirstSeenDate), downloadedAt: text(last?.downloadedAt),
      lastSuccess: registry?.collection.last_success ?? null, nextExpected: registry?.publication?.next_expected ?? null
    }
  })
  const notes: string[] = []
  const newest = rows.map(r => r.positions).filter((d): d is string => d != null).sort().at(-1)
  for (const r of rows) {
    if (!r.positions) notes.push(`${LEGS[r.id].label}: not loaded; the basket has no week until it is.`)
    else if (newest && r.positions < newest) notes.push(`${LEGS[r.id].label} positions are as of ${r.positions}, older than ${newest} for the other legs; the basket shows the latest week every leg reports.`)
    if (sources && !r.lastSuccess) notes.push(`${LEGS[r.id].label}: no successful run of its collector (${r.source}) is recorded.`)
  }
  return { rows, notes }
}
