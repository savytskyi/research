import { weeklyCot } from '../../shared/lib/cotChanges.ts'
import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { resolve, sep } from 'node:path'
import Papa from 'papaparse'
import { readDatasetText } from '../storage/datasets.ts'
import { loadOilMarket } from './oilMarket.ts'
import { loadPricing } from '../markets/pricing.ts'
import { loadOptionsAnalytics } from '../options/optionsAnalytics.ts'
import { loadOptionsVolatility } from '../options/optionsVolatility.ts'
import { loadPortWatch } from '../trade/portwatch.ts'
import { futuresAvailability } from '../../shared/lib/intelligence.ts'
import { ordinal } from '../../shared/lib/format.ts'
import { zScore } from '../../shared/lib/stats.ts'
import type {
  AssessmentDimension, ChangeCategory, ChangeItem, ChangeSourceStatus, ChangeWindow, DimensionSummary, Significance,
  SignificanceBasis, WhatChangedResponse
} from '../../shared/types/whatChanged.ts'

// One normalized feed of significant changes across the existing datasets. Statistics come
// from the existing prepared outputs where they exist (assessment, contract dashboard, options analytics,
// PortWatch z-scores, NGA severity); the remaining standardization (change z-scores and change percentiles)
// runs here once per request, never in the browser.

export const THRESHOLDS = { high: 95, medium: 80, low: 60 } as const
const SEVERITY_SCORE: Record<Significance, number> = { high: 96, medium: 85, low: 65 }
const DAY = 86_400_000
const TIERS: Significance[] = ['high', 'medium', 'low']

type Point = { date: string; value: number | null; roll?: boolean; publishedChange?: number | null }
type Series = { meta: Record<string, unknown>; points: Point[] }
export type WhatChangedLoaders = {
  eia: (id: string) => Promise<Series>
  cot: (id: 'wti' | 'brent') => Promise<{ meta: Record<string, unknown>; points: Array<Record<string, unknown> & { date: string }> }>
  options?: (endpoint: string, params: Record<string, string>) => Promise<unknown>
}
type Options = { window?: ChangeWindow; now?: Date }

// Statistics -------------------------------------------------------------------------------------------------
const finite = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)
const days = (a: string, b: string) => (Date.parse(b.slice(0, 10)) - Date.parse(a.slice(0, 10))) / DAY

function erf(x: number) {
  // Abramowitz & Stegun 7.1.26 (|error| < 1.5e-7)
  if (x === 0) return 0
  const t = 1 / (1 + 0.3275911 * Math.abs(x))
  const y = 1 - (((((1.061405429 * t - 1.453152027) * t) + 1.421413741) * t - 0.284496736) * t + 0.254829592) * t * Math.exp(-x * x)
  return x >= 0 ? y : -y
}
export const normalCdf = (z: number) => 0.5 * (1 + erf(z / Math.SQRT2))
/** Share of a normal distribution less extreme than |z|, in percent. */
export const scoreFromZ = (z: number) => (2 * normalCdf(Math.abs(z)) - 1) * 100

export function tierFor(score: number | null): Significance | null {
  if (!finite(score)) return null
  return score >= THRESHOLDS.high ? 'high' : score >= THRESHOLDS.medium ? 'medium' : score >= THRESHOLDS.low ? 'low' : null
}

/** Rank of |move| among historical |moves|, ties half weight; null below the minimum sample. */
export function magnitudePercentile(move: number, reference: number[], minimum = 60): number | null {
  return midpointPercentile(move, reference, minimum, Math.abs)
}

function midpointPercentile(value: number, sample: number[], minimum: number, transform = (x: number) => x) {
  if (!finite(value)) return null
  const target = transform(value)
  let below = 0, equal = 0, count = 0
  for (const item of sample) {
    if (!finite(item)) continue
    count += 1
    const comparison = transform(item)
    if (comparison < target) below += 1
    else if (comparison === target) equal += 1
  }
  return count && count >= minimum ? 100 * (below + 0.5 * equal) / count : null
}

function datedPoints(points: Point[]) {
  const unique = new Map<string, Point>()
  for (const point of points) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(point.date)) continue
    const time = Date.parse(point.date)
    if (Number.isFinite(time) && new Date(time).toISOString().slice(0, 10) === point.date) unique.set(point.date, point)
  }
  return [...unique.values()].sort((a, b) => a.date.localeCompare(b.date))
}

function lookbackStart(date: string, years: number) {
  const year = Number(date.slice(0, 4)) - Math.trunc(years)
  const base = Date.parse(`${year}${date.slice(4)}`)
  const clamped = date.endsWith('-02-29') && new Date(base).getUTCMonth() === 2 ? base - DAY : base
  return clamped - Math.round((years % 1) * 365.25) * DAY
}

/** Compare month/day on a common leap-year calendar, including the year-end wrap. */
function seasonalDistance(a: string, b: string) {
  const diff = Math.abs(days(`2000${a.slice(4)}`, `2000${b.slice(4)}`))
  return Math.min(diff, 366 - diff)
}

export type Surprise = {
  current: number; previous: number | null; date: string; previousDate: string | null; change: number | null
  z: number | null; sample: number; basis: 'seasonal' | 'trailing' | null; levelPercentile: number | null; reason: string | null
}

/**
 * Latest observation vs the previous one, standardized against historical changes between consecutive
 * observations. Seasonal: changes ending within ±seasonalDays of the same calendar date in prior years (inside
 * the lookback); falls back to all trailing changes. Changes across a gap longer than maxGapDays never count.
 */
export function changeSurprise(points: Point[], { maxGapDays = 10, years = 5, seasonalDays = 21, minSeasonal = 15, minTrailing = 52, seasonal = true } = {}): Surprise | null {
  const rows = datedPoints(points)
  let latest = rows.length - 1
  while (latest >= 0 && !finite(rows[latest].value)) latest -= 1
  if (latest < 0) return null
  const last = rows[latest]
  const current = last.value as number
  const prev = rows[latest - 1]
  const start = lookbackStart(last.date, years)
  const levels = rows.slice(0, latest + 1).filter(row => Date.parse(row.date) >= start)
    .map(row => row.value).filter(finite)
  const levelPercentile = midpointPercentile(current, levels, 52)
  const base = { current, date: last.date, levelPercentile }
  const gap = prev ? days(prev.date, last.date) : null
  if (!prev || !finite(prev.value) || (gap != null && gap > maxGapDays)) return {
    ...base,
    previous: null, previousDate: null, change: null, z: null, sample: 0, basis: null,
    reason: !prev ? 'Only one observation' : !finite(prev.value) ? 'Previous report has no value' : `Gap of ${gap} days since the previous observation`
  }
  const change = last.publishedChange === undefined ? current - prev.value : last.publishedChange
  if (!finite(change)) return {
    ...base, previous: prev.value, previousDate: prev.date, change: null, z: null, sample: 0, basis: null,
    reason: 'Published change unavailable'
  }
  const result = { ...base, previous: prev.value, previousDate: prev.date, change }
  const pairs: Array<{ date: string; change: number }> = []
  for (let i = 1; i < latest; i += 1) {
    const a = rows[i - 1], b = rows[i]
    if (!finite(a.value) || !finite(b.value) || b.roll || Date.parse(b.date) < start || days(a.date, b.date) > maxGapDays) continue
    const historicalChange = b.publishedChange === undefined ? b.value - a.value : b.publishedChange
    if (finite(historicalChange)) pairs.push({ date: b.date, change: historicalChange })
  }
  const seasonalPairs = seasonal ? pairs.filter(p => days(p.date, last.date) > 180 && seasonalDistance(p.date, last.date) <= seasonalDays) : []
  const [sample, basis] = seasonalPairs.length >= minSeasonal ? [seasonalPairs, 'seasonal' as const]
    : pairs.length >= minTrailing ? [pairs, 'trailing' as const] : [[], null]
  if (!basis) return { ...result, z: null, sample: pairs.length, basis: null, reason: `${pairs.length} historical changes; ${minTrailing} required` }
  const z = zScore(change, sample.map(p => p.change))
  return { ...result, z, sample: sample.length, basis, reason: z == null ? 'No historical variation' : null }
}

/** Day-over-day moves (absolute or percent) of a daily series in the trailing window before `end`. */
export function dailyMoves(points: Point[], { years = 5, end = null as string | null, percent = false, maxGapDays = 5 } = {}) {
  const rows = datedPoints(points).filter(r => !end || r.date <= end)
  // Carry roll markers through a missing price so that the next valid point
  // cannot be compared against a different contract.
  const comparable: Array<Point & { value: number }> = []
  let rolled = false
  for (const row of rows) {
    rolled ||= !!row.roll
    if (!finite(row.value)) continue
    comparable.push({ ...row, value: row.value, roll: rolled })
    rolled = false
  }
  const last = comparable.at(-1)
  if (!last) return []
  const start = lookbackStart(end ?? last.date, years)
  const moves: number[] = []
  for (let i = 1; i < comparable.length; i += 1) {
    const a = comparable[i - 1], b = comparable[i]
    if (b.roll || Date.parse(a.date) < start || days(a.date, b.date) > maxGapDays) continue
    if (percent) {
      if (a.value > 0) moves.push(100 * (b.value - a.value) / a.value)
    }
    else moves.push(b.value - a.value)
  }
  return moves
}

// Formatting -------------------------------------------------------------------------------------------------
function num(value: number | null | undefined, digits = 2, signed = false) {
  if (!finite(value)) return '—'
  const text = Math.abs(value).toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })
  return `${value < 0 ? '−' : signed ? '+' : ''}${text}`
}
const pct = (value: number | null | undefined, digits = 1) => finite(value) ? `${num(value, digits, true)}%` : '—'
const sigma = (z: number) => `${num(z, 1, true)}σ`

// Item construction --------------------------------------------------------------------------------------------
type Draft = Omit<ChangeItem, 'score' | 'significance' | 'stale' | 'staleReason'> & {
  score: number | null; staleAfterDays?: number; staleReason?: string | null
}

function rule(score: Significance | null, label: string): SignificanceBasis | null {
  return score ? { kind: 'rule', value: SEVERITY_SCORE[score], label } : null
}
function severity(level: Significance, label: string): SignificanceBasis {
  return { kind: 'severity', value: SEVERITY_SCORE[level], label }
}
/** Two-step threshold rule: |value| ≥ 2×threshold → high, ≥ threshold → medium, else none. */
function thresholdRule(value: number | null, threshold: number, high = threshold * 2): Significance | null {
  if (!finite(value)) return null
  const size = Math.abs(value)
  return size >= high ? 'high' : size >= threshold ? 'medium' : null
}

function finalize(draft: Draft, today: string): ChangeItem {
  const { staleAfterDays, staleReason: explicit, ...item } = draft
  const age = item.currentDate ? days(item.currentDate, today) : null
  const staleReason = explicit ?? (staleAfterDays != null && age != null && age > staleAfterDays
    ? `Latest observation ${item.currentDate} is ${Math.round(age)} days old (limit ${staleAfterDays})` : null)
  let significance = tierFor(item.score)
  // Stale observations are not actionable: they stay visible but never rank above Low.
  if (staleReason && significance && significance !== 'low') significance = 'low'
  return { ...item, score: item.score == null ? null : Math.round(item.score * 10) / 10, significance, stale: !!staleReason, staleReason }
}

/** Ranked: tier, then score, then most recent. */
export function rankItems(items: ChangeItem[]) {
  const order = (s: Significance | null) => s ? TIERS.indexOf(s) : 3
  return [...items].sort((a, b) => order(a.significance) - order(b.significance) || (b.score ?? 0) - (a.score ?? 0)
    || (b.timestamp ?? b.currentDate ?? '').localeCompare(a.timestamp ?? a.currentDate ?? ''))
}

export function inWindow(item: ChangeItem, window: ChangeWindow, today: string) {
  return window === 'latest' || (item.timestamp ?? item.currentDate ?? '').slice(0, 10) === today
}

// Sources ----------------------------------------------------------------------------------------------------
type Collected = { items: Draft[]; status: ChangeSourceStatus[] }
const status = (id: string, label: string, link: string, value: ChangeSourceStatus['status'], latest: string | null, detail: string | null = null): ChangeSourceStatus =>
  ({ id, label, link, status: value, latest, detail })
const failure = (error: unknown) => error instanceof Error ? error.message : String(error)

type ContractRow = { contract_id: string; rank: number; price: number | null; price_at?: string }
type Dashboard = {
  status?: string
  limitation?: string | null
  latest?: { trading_date?: string; observed_at?: string; price_type?: string }
  curves?: Array<{
    product: string;
    reason?: string | null;
    contracts: ContractRow[];
    changes?: Record<string, {
      baselineDate: string | null;
      values: Array<{
        contractId: string;
        value: number | null
      }>
    }>
  }>
  curveRegime?: { current: string | null; previous: string | null; baselineDate: string | null; importantChangeUsd: number }
  spreads?: Array<{ id: string; name: string; unit: string; value: number | null; percentile5y: number | null
    changes?: Record<string, { baselineDate: string | null; value: number | null; roll: boolean; reason: string | null }>
    history?: Array<{ date: string; value: number | null; roll?: boolean }> }>
}
type PricingSeries = { status?: string; latestDate?: string; points: Array<Point & { percentile5y?: number | null }> }

async function pricingSeries(root: string, id: string) {
  try {
    return await loadPricing(root, id) as PricingSeries
  } catch {
    return null
  }
}

const CURVE = [['cl1_cl2', 'CL1−CL2', 2, 'wti_m1_m2'], ['cl1_cl3', 'CL1−CL3', 3, 'wti_m1_m3'], ['cl1_cl6', 'CL1−CL6', 6, null]] as const
export const FUTURES_SOURCE_LABEL = 'Listed futures (IBKR): prices, curve & cracks'

async function marketItems(root: string, today: string): Promise<Collected> {
  const items: Draft[] = [], statuses: ChangeSourceStatus[] = []
  let dashboard: Dashboard
  try {
    dashboard = await loadPricing(root, null, 'contracts') as Dashboard
  }
  catch (error) {
    const verdict = futuresAvailability(null, { today, error: failure(error) })
    return { items, status: [status('contracts', FUTURES_SOURCE_LABEL, '/pricing', verdict.status, null, verdict.detail)] }
  }
  // One verdict shared with Market Pulse (src/lib/intelligence.ts): a missing or unusable curve is never "ok".
  const verdict = futuresAvailability(dashboard, { today })
  const tradingDate = verdict.tradingDate
  const live = verdict.live
  const stale = verdict.status === 'stale' ? verdict.detail : null
  statuses.push(status('contracts', FUTURES_SOURCE_LABEL, '/pricing', verdict.status, verdict.tradingDate, verdict.detail))
  if (verdict.status === 'unavailable') return { items, status: statuses }
  const [wtiSpot, brentSpot, dieselCrack, gasolineCrack, ...archival] = await Promise.all([
    pricingSeries(root, 'wti_spot'), pricingSeries(root, 'brent_spot'), pricingSeries(root, 'nyh_diesel_crack'),
    pricingSeries(root, 'nyh_gasoline_crack'), ...CURVE.map(([, , , ref]) => ref ? pricingSeries(root, ref) : Promise.resolve(null))])

  // Outright front-month prices: identical contract vs its previous settlement (dashboard 1D change).
  for (const [product, label, spot, spotLabel] of [
    [
      'CL',
      'WTI (CL1)',
      wtiSpot,
      'WTI Cushing spot'
    ],
    [
      'BZ',
      'Brent (BZ1)',
      brentSpot,
      'Brent Europe spot'
    ]
  ] as const) {
    const curve = dashboard.curves?.find(c => c.product === product)
    const front = curve?.contracts.find(c => c.rank === 1)
    const day = curve?.changes?.['1D']
    const change = day?.values.find(v => v.contractId === front?.contract_id)?.value
    if (!front || !finite(front.price) || !finite(change)) continue
    const previous = front.price - change
    const move = previous > 0 ? 100 * change / previous : null
    const reference = spot ? dailyMoves(spot.points, { percent: true, end: day?.baselineDate ?? null }) : []
    const q = move == null ? null : magnitudePercentile(move, reference, 252)
    items.push({
      id: `price/${product}`,
      category: 'price',
      dimension: null,
      title: label,
      source: `IBKR · ${front.contract_id}`,
      link: '/pricing',
      previous,
      current: front.price,
      change,
      unit: 'USD/bbl',
      previousLabel: `$${num(previous)}`,
      currentLabel: `$${num(front.price)}`,
      changeLabel: `${num(change, 2, true)} (${pct(move, 2)})`,
      previousDate: day?.baselineDate ?? null,
      currentDate: tradingDate,
      timestamp: front.price_at ?? dashboard.latest?.observed_at ?? null,
      score: q,
      basis: q == null ? [] : [{ kind: 'change_percentile', value: q, label: `${ordinal(q)} percentile daily move vs 5Y ${spotLabel}` }],
      explanation: `${front.contract_id} ${live ? 'live mark' : 'settlement'} vs the previous final settlement of the same contract. Ranked by the size of the % move against five years of ${spotLabel} daily moves (front-month proxy).`,
      staleReason: stale
    })
  }

  // Curve spreads and regime.
  CURVE.forEach(([id, label, , refId], index) => {
    const spread = dashboard.spreads?.find(s => s.id === id)
    const day = spread?.changes?.['1D']
    if (!spread || !finite(spread.value) || !day || !finite(day.value) || day.roll) return
    const own = (spread.history ?? []).filter(p => !tradingDate || p.date < tradingDate)
    let basis: SignificanceBasis | null, score: number | null
    const ownMoves = dailyMoves(own, { end: day.baselineDate })
    const ownQ = magnitudePercentile(day.value, ownMoves, 60)
    const ref = archival[index]
    const refQ = ownQ == null && ref ? magnitudePercentile(day.value, dailyMoves(ref.points, { end: day.baselineDate }), 252) : null
    if (ownQ != null) {
      score = ownQ
      basis = {
        kind: 'change_percentile',
        value: ownQ,
        label: `${ordinal(ownQ)} percentile daily change (${ownMoves.length} settlement sessions)`
      }
    }
    else if (refQ != null) {
      score = refQ
      basis = {
        kind: 'change_percentile',
        value: refQ,
        label: `${ordinal(refQ)} percentile vs archival EIA ${refId?.replace(
          'wti_',
          ''
        ).replace(
          '_',
          '−'
        ).toUpperCase()} daily changes (5Y through ${day.baselineDate ?? ref?.latestDate})`
      }
    }
    else {
      const threshold = dashboard.curveRegime?.importantChangeUsd
      const level = finite(threshold) ? thresholdRule(day.value, threshold) : null
      basis = rule(level, `Rule: |1D change| ≥ $${threshold} (assessment important-change threshold); spread history too short for a percentile`)
      score = level ? SEVERITY_SCORE[level] : null
    }
    const context: SignificanceBasis[] = finite(spread.percentile5y) ? [{
      kind: 'level_percentile',
      value: spread.percentile5y,
      label: `Level at ${ordinal(spread.percentile5y)} 5Y percentile`
    }] : []
    items.push({
      id: `curve/${id}`,
      category: 'curve',
      dimension: 'curve',
      title: label,
      source: 'IBKR listed contracts',
      link: '/pricing',
      previous: spread.value - day.value,
      current: spread.value,
      change: day.value,
      unit: 'USD/bbl',
      previousLabel: `$${num(spread.value - day.value)}`,
      currentLabel: `$${num(spread.value)}`,
      changeLabel: num(day.value, 2, true),
      previousDate: day.baselineDate,
      currentDate: tradingDate,
      timestamp: dashboard.latest?.observed_at ?? null,
      score,
      basis: [...(basis ? [basis] : []), ...context],
      explanation: `${label} ${spread.value >= 0 ? 'backwardation' : 'contango'} of $${num(Math.abs(spread.value))}; positive = backwardation. Change vs the previous settlement with identical legs (rolls excluded).`,
      staleReason: stale
    })
  })
  const { current: regimeNow, previous: regimeBefore, baselineDate } = dashboard.curveRegime ?? {}
  if (regimeNow && regimeBefore && regimeNow !== regimeBefore) {
    const flip = (regimeNow === 'backwardation' && regimeBefore === 'contango') || (regimeNow === 'contango' && regimeBefore === 'backwardation')
    const level: Significance = flip ? 'high' : 'medium'
    items.push({
      id: 'curve/regime',
      category: 'curve',
      dimension: 'curve',
      title: 'CL curve regime',
      source: 'IBKR listed contracts',
      link: '/oil-market',
      previous: regimeBefore,
      current: regimeNow,
      change: null,
      unit: '',
      previousLabel: regimeBefore,
      currentLabel: regimeNow,
      changeLabel: `${regimeBefore} → ${regimeNow}`,
      previousDate: baselineDate ?? null,
      currentDate: tradingDate,
      timestamp: dashboard.latest?.observed_at ?? null,
      score: SEVERITY_SCORE[level],
      basis: [severity(level, flip ? 'Regime flip between backwardation and contango' : 'Regime change')],
      explanation: 'Assessment curve classification at the latest observation and its previous comparable settlement.',
      staleReason: stale
    })
  }

  // Product cracks: listed front-rank cracks, ranked against NYH spot crack daily changes.
  for (const [id, label, spot, spotLabel] of [
    [
      'ho1_crack',
      'HO crack (HO1×42 − CL1)',
      dieselCrack,
      'NYH diesel'
    ],
    [
      'rb1_crack',
      'RB crack (RB1×42 − CL1)',
      gasolineCrack,
      'NYH gasoline'
    ]
  ] as const) {
    const spread = dashboard.spreads?.find(s => s.id === id)
    const day = spread?.changes?.['1D']
    if (!spread || !finite(spread.value) || !day || !finite(day.value) || day.roll) continue
    const previous = spread.value - day.value
    const q = spot ? magnitudePercentile(day.value, dailyMoves(spot.points, { end: day.baselineDate }), 252) : null
    items.push({
      id: `products/${id}`,
      category: 'products',
      dimension: 'products',
      title: label,
      source: 'IBKR listed contracts',
      link: '/pricing',
      previous,
      current: spread.value,
      change: day.value,
      unit: 'USD/bbl',
      previousLabel: `$${num(previous)}`,
      currentLabel: `$${num(spread.value)}`,
      changeLabel: `${num(day.value, 2, true)} (${pct(previous ? 100 * day.value / Math.abs(previous) : null)})`,
      previousDate: day.baselineDate,
      currentDate: tradingDate,
      timestamp: dashboard.latest?.observed_at ?? null,
      score: q,
      basis: [
        ...(q == null ? [] : [{ kind: 'change_percentile' as const, value: q, label: `${ordinal(q)} percentile daily change vs 5Y ${spotLabel} spot crack` }]),
        ...(finite(spread.percentile5y) ? [{
          kind: 'level_percentile' as const,
          value: spread.percentile5y,
          label: `Level at ${ordinal(spread.percentile5y)} 5Y percentile`
        }] : [])
      ],
      explanation: `Front-rank crack in $/bbl of crude. Ranked by |1D change| against five years of ${spotLabel} spot crack daily changes (listed-crack history is too short).`,
      staleReason: stale
    })
  }
  return { items, status: statuses }
}

/** EIA weekly series: dataset id, title, category, assessment dimension, /eia/<slug> chart route. */
export const EIA: Array<[string, string, ChangeCategory, AssessmentDimension, string]> = [
  ['us_commercial_crude_stocks_weekly', 'US commercial crude stocks', 'inventories', 'inventories', 'crude-stocks'],
  ['cushing_crude_stocks_weekly', 'Cushing crude stocks', 'inventories', 'physical', 'cushing'],
  ['us_gasoline_stocks_weekly', 'US gasoline stocks', 'inventories', 'products', 'gasoline'],
  ['us_distillate_stocks_weekly', 'US distillate stocks', 'inventories', 'products', 'distillates'],
  ['us_spr_crude_stocks_weekly', 'US SPR crude stocks', 'inventories', 'inventories', 'spr'],
  ['us_crude_production_weekly', 'US crude production', 'supply', 'supply', 'production'],
  ['us_crude_imports_weekly', 'US crude imports', 'supply', 'physical', 'imports'],
  ['us_crude_exports_weekly', 'US crude exports', 'supply', 'physical', 'exports'],
  ['us_refiner_crude_inputs_weekly', 'US refinery crude inputs', 'demand', 'physical', 'refinery-inputs'],
  ['us_refinery_utilization_weekly', 'US refinery utilization', 'demand', 'physical', 'refinery-utilization'],
  ['us_gasoline_product_supplied_weekly', 'US gasoline product supplied', 'demand', 'demand', 'gasoline-demand'],
  ['us_distillate_product_supplied_weekly', 'US distillate product supplied', 'demand', 'demand', 'distillate-demand'],
  ['us_jetfuel_product_supplied_weekly', 'US jet fuel product supplied', 'demand', 'demand', 'jet-fuel']
]

/** EIA native units → display: stocks in million barrels, flows in kb/d, utilization in %. */
function eiaDisplay(unit: string) {
  const u = unit.toUpperCase()
  if (u === 'MBBL') return { unit: 'mb', scale: 1 / 1000, digits: 1, suffix: ' mb' }
  if (u === 'MBBL/D') return { unit: 'kb/d', scale: 1, digits: 0, suffix: ' kb/d' }
  if (u === '%') return { unit: '%', scale: 1, digits: 1, suffix: '%' }
  return { unit, scale: 1, digits: 1, suffix: unit ? ` ${unit}` : '' }
}

async function eiaItems(loaders: WhatChangedLoaders): Promise<Collected> {
  const items: Draft[] = []
  let latest: string | null = null
  const failures: string[] = []
  await Promise.all(EIA.map(async ([id, title, category, dimension, slug]) => {
    let series: Series
    try {
      series = await loaders.eia(id)
    } catch (error) {
      failures.push(`${title}: ${failure(error)}`)
      return
    }
    const s = changeSurprise(series.points, { maxGapDays: 10 })
    if (!s || s.change == null) return
    if (!latest || s.date > latest) latest = s.date
    const display = eiaDisplay(String(series.meta.unit ?? ''))
    const z = s.z
    const stock = category === 'inventories'
    const word = stock ? (s.change < 0 ? 'draw' : 'build') : (s.change < 0 ? 'decline' : 'increase')
    items.push({
      id: `eia/${id}`,
      category,
      dimension,
      title,
      source: 'EIA weekly',
      link: `/eia/${slug}`,
      previous: s.previous == null ? null : s.previous * display.scale,
      current: s.current * display.scale,
      change: s.change * display.scale,
      unit: display.unit,
      previousLabel: `${num(s.previous == null ? null : s.previous * display.scale, display.digits)}${display.suffix}`,
      currentLabel: `${num(s.current * display.scale, display.digits)}${display.suffix}`,
      changeLabel: `${num(s.change * display.scale, display.digits, true)}${display.suffix}${z == null ? '' : ` · ${num(Math.abs(z), 1)}σ ${word}`}`,
      previousDate: s.previousDate,
      currentDate: s.date,
      timestamp: (series.meta.availableDate as string | null) || s.date,
      score: z == null ? null : scoreFromZ(z),
      basis: [
        ...(z == null ? [] : [{
          kind: 'change_zscore' as const,
          value: z,
          label: `${sigma(z)} vs ${s.sample} ${s.basis === 'seasonal' ? 'same-season weekly changes (prior 5Y, ±3 weeks)' : 'weekly changes (trailing 5Y)'}`
        }]),
        ...(s.levelPercentile == null ? [] : [{
          kind: 'level_percentile' as const,
          value: s.levelPercentile,
          label: `Level at ${ordinal(s.levelPercentile)} 5Y percentile`
        }])
      ],
      explanation: `Week ending ${s.date} vs ${s.previousDate}. Standardized surprise: the weekly change minus the mean ${s.basis === 'seasonal' ? 'same-season' : 'trailing'} change, divided by its standard deviation.${s.reason ? ` ${s.reason}.` : ''}`,
      staleAfterDays: 21
    })
  }))
  const age = latest ? latest : null
  return {
    items,
    status: [status(
      'eia',
      'EIA weekly petroleum',
      '/eia/overview',
      failures.length === EIA.length ? 'unavailable' : failures.length ? 'partial' : 'ok',
      age,
      failures[0] ?? null
    )]
  }
}

/**
 * One freshness entry per COT leg: CFTC (WTI) and ICE Futures Europe (Brent) publish on their own calendars (a U.S.
 * holiday delays only the CFTC), so a newer Brent report must never make the WTI leg read as current, or vice versa.
 */
export const COT_LEGS = [
  { id: 'wti', status: 'cot_wti', label: 'COT positioning · WTI (CFTC)', title: 'Managed money net · WTI' },
  { id: 'brent', status: 'cot_brent', label: 'COT positioning · Brent (ICE)', title: 'Managed money net · Brent' }
] as const

async function cotItems(loaders: WhatChangedLoaders): Promise<Collected> {
  const items: Draft[] = []
  const statuses: ChangeSourceStatus[] = []
  for (const { id, status: statusId, label: statusLabel, title: label } of COT_LEGS) {
    let response
    try {
      response = await loaders.cot(id)
    } catch (error) {
      statuses.push(status(statusId, statusLabel, `/cot/${id}/managed-money`, 'unavailable', null, failure(error)))
      continue
    }
    // These items are the futures-only reports (the COT page default); a combined-report series under the same id
    // would mix the two reports' levels and changes, so it is refused rather than shown.
    if (response.meta.report != null && response.meta.report !== 'futures_only') {
      statuses.push(status(
        statusId,
        statusLabel,
        `/cot/${id}/managed-money`,
        'unavailable',
        null,
        `expected the futures-only report, got ${String(response.meta.report)}`
      ))
      continue
    }
    const latest = response.points.at(-1)?.date ?? null
    statuses.push(status(statusId, statusLabel, `/cot/${id}/managed-money`, 'ok', latest, latest ? `Positions as of ${latest}` : null))
    const points = weeklyCot(response.points, id === 'brent').map(p => ({
      date: p.date,
      value: finite(p.managedNet) ? p.managedNet : null,
      publishedChange: p.managedNetChange === undefined ? undefined : finite(p.managedNetChange) ? p.managedNetChange : null
    }))
    const s = changeSurprise(points, { maxGapDays: 10, years: 3, seasonal: false, minTrailing: 52 })
    if (!s || s.change == null) continue
    const point = response.points.find(point => point.date === s.date)
    const share = point?.managedNetPctOi
    const receipt = point?.availableDate || point?.releaseDate
    const z = s.z
    items.push({
      id: `cot/${id}`,
      category: 'positioning',
      dimension: 'positioning',
      title: label,
      source: String(response.meta.sourceShort ?? 'CFTC/ICE'),
      link: `/cot/${id}/managed-money`,
      previous: s.previous,
      current: s.current,
      change: s.change,
      unit: 'contracts',
      previousLabel: num(s.previous, 0),
      currentLabel: num(s.current, 0),
      changeLabel: `${num(s.change, 0, true)} contracts`,
      previousDate: s.previousDate,
      currentDate: s.date,
      timestamp: typeof receipt === 'string' ? receipt : (latest === s.date && ((response.meta.availableDate as string | null) || (response.meta.releaseDate as string | null))) || s.date,
      score: z == null ? null : scoreFromZ(z),
      basis: [
        ...(z == null ? [] : [{ kind: 'change_zscore' as const, value: z, label: `${sigma(z)} vs ${s.sample} weekly changes (trailing 3Y)` }]),
        ...(s.levelPercentile == null ? [] : [{
          kind: 'level_percentile' as const,
          value: s.levelPercentile,
          label: `Net at ${ordinal(s.levelPercentile)} 3Y percentile`
        }])
      ],
      explanation: `Futures-only report of ${s.date} vs ${s.previousDate}.${finite(share) ? ` Net = ${num(
        share,
        1
      )}% of open interest.` : ''} Positioning flow, not a forecast; crowding is on the COT page.`,
      staleAfterDays: 14
    })
  }
  return { items, status: statuses }
}

type FlipPoint = {
  trading_date: string;
  captured_at?: string;
  contract: string;
  future_price: number | null;
  signed_gex_ratio: number | null;
  gamma_regime: string | null;
  gamma_flip_proxy: number | null
}
type WallPoint = { strike: number | null } | null
type Walls = {
  status: string;
  current?: {
    actual_date?: string;
    future_price?: number | null;
    contract?: string;
    call_wall?: WallPoint;
    put_wall?: WallPoint;
    gross_wall?: WallPoint;
    snapshot?: { captured_at?: string }
  }
  comparisons?: Array<{ status?: string; actual_date?: string; call_wall?: WallPoint; put_wall?: WallPoint; gross_wall?: WallPoint }>
}
type Mover = {
  strike: number;
  right: 'C' | 'P' | null;
  oi_change: number | null;
  open_interest: number | null;
  oi_compare: number | null;
  volume: number | null;
  volume_avg: number | null;
  volume_spike: number | null
}
type Overview = {
  status?: string;
  summary?: Record<string, number | null> | null;
  comparison?: Record<string, number | null> | null;
  changes?: Record<string, number | null> | null
  snapshots?: { current?: { snapshot?: { trading_date?: string; captured_at?: string } | null }; comparison?: { snapshot?: { trading_date?: string } | null } }
  freshness?: { stale?: boolean; latest_trading_date?: string | null }
}

const GAMMA_LABELS: Record<string, string> = { positive_proxy: 'positive (proxy)', near_zero: 'near zero', negative_proxy: 'negative (proxy)' }
const OPTIONS_STALE_DAYS = 3  // assessment rules.market_state.options.stale_after_days

async function optionsItems(root: string, loaders: WhatChangedLoaders, today: string, importantIvChange?: number, signal?: AbortSignal): Promise<Collected> {
  const items: Draft[] = [], notes: string[] = []
  const call = loaders.options ?? ((endpoint: string, params: Record<string, string>) => loadOptionsAnalytics(root, endpoint, new URLSearchParams(params), undefined, undefined, signal))
  const safe = async <T,>(endpoint: string, params: Record<string, string>): Promise<T | null> => {
    try {
      return await call(endpoint, params) as T
    } catch (error) {
      notes.push(`${endpoint}: ${failure(error)}`)
      return null
    }
  }
  let latest: string | null = null
  const seen = (date: string | null | undefined) => {
    if (date && (!latest || date > latest)) latest = date
  }

  // Volatility: 30-day constant-maturity ATM IV (published volatility generation).
  try {
    const vol = await loadOptionsVolatility(root) as {
      status: string;
      metrics?: {
        daily?: Array<{
          tradingDate: string;
          timestamp: string;
          contract: string;
          atmIv30d: number | null
        }>;
        ivRank?: { windows?: Array<{
            id: string;
            percentile: number | null
          }> }
      }
    }
    const daily = (vol.metrics?.daily ?? []).filter(d => finite(d.atmIv30d))
    const last = daily.at(-1), prev = daily.at(-2)
    seen(last?.tradingDate)
    if (last && prev) {
      const change = last.atmIv30d! - prev.atmIv30d!
      const moves = daily.slice(1).map((d, i) => d.atmIv30d! - daily[i].atmIv30d!).slice(0, -1)
      const q = magnitudePercentile(change, moves, 60)
      const level = q == null && finite(importantIvChange) ? thresholdRule(change, importantIvChange) : null
      const ivPct = vol.metrics?.ivRank?.windows?.find(w => w.id === '1y')?.percentile ?? vol.metrics?.ivRank?.windows?.find(w => w.id === 'all')?.percentile
      items.push({
        id: 'options/atm_iv_30d', category: 'volatility', dimension: 'volatility', title: 'CL 30-day ATM IV', source: 'Options analytics (IBKR)',
        link: '/options-flow/volatility', previous: prev.atmIv30d, current: last.atmIv30d, change, unit: 'vol pts',
        previousLabel: `${num(prev.atmIv30d, 1)}%`, currentLabel: `${num(last.atmIv30d, 1)}%`, changeLabel: `${num(change, 1, true)} vol pts`,
        previousDate: prev.tradingDate, currentDate: last.tradingDate, timestamp: last.timestamp,
        score: q ?? (level ? SEVERITY_SCORE[level] : null),
        basis: [
          ...(q != null ? [{ kind: 'change_percentile' as const, value: q, label: `${ordinal(q)} percentile daily IV change (${moves.length} sessions)` }]
            : level ? [rule(level, `Rule: |change| ≥ ${importantIvChange} vol pts (assessment important-IV-change threshold); history too short for a percentile`)!] : []),
          ...(finite(ivPct) ? [{ kind: 'level_percentile' as const, value: ivPct, label: `IV at ${ordinal(ivPct)} percentile` }] : [])
        ],
        explanation: 'Constant-maturity 30-day CL ATM implied volatility, latest daily value vs the previous trading day.',
        staleAfterDays: OPTIONS_STALE_DAYS
      })
    } else if (vol.status !== 'available') notes.push('Volatility: no published curve')
  } catch (error) { notes.push(`volatility: ${failure(error)}`) }

  // Gamma regime / flip proxy (front contract) and walls.
  const [flip, walls] = await Promise.all([
    safe<{ points?: FlipPoint[] }>('gamma-flip-history', { rank: '1' }),
    safe<Walls>('gamma-walls', { rank: '1', compare: 'previous' })
  ])
  const points = flip?.points ?? []
  const b = points.at(-1), a = points.at(-2)
  seen(b?.trading_date)
  if (a && b && a.contract === b.contract) {
    const common = { source: `Options analytics · ${b.contract}`, link: '/options-flow/gamma', previousDate: a.trading_date, currentDate: b.trading_date,
      timestamp: b.captured_at ?? b.trading_date, staleAfterDays: OPTIONS_STALE_DAYS, category: 'options' as const, dimension: 'options' as const }
    if (a.gamma_regime && b.gamma_regime && a.gamma_regime !== b.gamma_regime) {
      const flipSign = (a.gamma_regime === 'positive_proxy' && b.gamma_regime === 'negative_proxy') || (a.gamma_regime === 'negative_proxy' && b.gamma_regime === 'positive_proxy')
      const level: Significance = flipSign ? 'high' : 'medium'
      items.push({
        ...common,
        id: 'options/gamma_regime',
        title: 'Gamma regime (signed-GEX proxy)',
        previous: a.gamma_regime,
        current: b.gamma_regime,
        change: null,
        unit: '',
        previousLabel: GAMMA_LABELS[a.gamma_regime] ?? a.gamma_regime,
        currentLabel: GAMMA_LABELS[b.gamma_regime] ?? b.gamma_regime,
        changeLabel: `${GAMMA_LABELS[a.gamma_regime] ?? a.gamma_regime} → ${GAMMA_LABELS[b.gamma_regime] ?? b.gamma_regime}`,
        score: SEVERITY_SCORE[level],
        basis: [severity(level, 'Regime change')],
        explanation: 'Signed-GEX is a sign convention (calls +, puts −), not observed dealer positioning.'
      })
    }
    if (finite(a.signed_gex_ratio) && finite(b.signed_gex_ratio)) {
      const change = b.signed_gex_ratio - a.signed_gex_ratio
      const level = thresholdRule(change, 0.25)
      items.push({
        ...common,
        id: 'options/gex_ratio',
        title: 'Signed GEX / gross GEX (front)',
        previous: a.signed_gex_ratio,
        current: b.signed_gex_ratio,
        change,
        unit: 'ratio',
        previousLabel: num(a.signed_gex_ratio),
        currentLabel: num(b.signed_gex_ratio),
        changeLabel: num(change, 2, true),
        score: level ? SEVERITY_SCORE[level] : null,
        basis: level ? [rule(level, 'Rule: |Δ ratio| ≥ 0.25 (high ≥ 0.50)')!] : [],
        explanation: 'Net of the signed-GEX proxy as a share of gross gamma exposure. A sign convention, not dealer positioning.'
      })
    }
    if (finite(a.gamma_flip_proxy) && finite(b.gamma_flip_proxy) && finite(b.future_price) && b.future_price > 0) {
      const change = b.gamma_flip_proxy - a.gamma_flip_proxy
      const share = 100 * change / b.future_price
      const level = thresholdRule(share, 1)
      items.push({
        ...common,
        id: 'options/gamma_flip',
        title: 'Gamma flip proxy (front)',
        previous: a.gamma_flip_proxy,
        current: b.gamma_flip_proxy,
        change,
        unit: 'USD/bbl',
        previousLabel: `$${num(a.gamma_flip_proxy)}`,
        currentLabel: `$${num(b.gamma_flip_proxy)}`,
        changeLabel: `${num(change, 2, true)} (${pct(share)} of F)`,
        score: level ? SEVERITY_SCORE[level] : null,
        basis: level ? [rule(level, 'Rule: move ≥ 1% of the futures price (high ≥ 2%)')!] : [],
        explanation: 'Price where the summed signed-GEX proxy of a static-IV profile crosses zero; not a dealer gamma flip.'
      })
    }
  } else if (a && b) notes.push(`Gamma: front contract rolled ${a.contract} → ${b.contract}; no like-for-like comparison`)
  else notes.push(`Gamma: ${points.length} front snapshot(s); two required for a change`)

  const comparison = walls?.status === 'ok' ? walls.comparisons?.find(c => c.status === 'ok') : undefined
  if (walls?.current && comparison) {
    const price = walls.current.future_price
    for (const [key, label] of [['call_wall', 'Call gamma wall'], ['put_wall', 'Put gamma wall'], ['gross_wall', 'Gross gamma wall']] as const) {
      const before = comparison[key]?.strike, after = walls.current[key]?.strike
      if (!finite(before) || !finite(after) || before === after) continue
      const share = finite(price) && price > 0 ? 100 * Math.abs(after - before) / price : null
      const level: Significance = share != null && share >= 2 ? 'high' : 'medium'
      items.push({
        id: `options/${key}`,
        category: 'options',
        dimension: 'options',
        title: `${label} (front)`,
        source: `Options analytics · ${walls.current.contract ?? 'front'}`,
        link: '/options-flow/gamma',
        previous: before,
        current: after,
        change: after - before,
        unit: 'strike',
        previousLabel: num(before),
        currentLabel: num(after),
        changeLabel: `${num(after - before, 2, true)}${share == null ? '' : ` (${num(share, 1)}% of F)`}`,
        previousDate: comparison.actual_date ?? null,
        currentDate: walls.current.actual_date ?? null,
        timestamp: walls.current.snapshot?.captured_at ?? walls.current.actual_date ?? null,
        score: SEVERITY_SCORE[level],
        basis: [rule(level, 'Rule: wall strike moved (high when ≥ 2% of the futures price)')!],
        explanation: 'Strike with the largest gross gamma concentration. Descriptive only: a wall is not a price barrier.',
        staleAfterDays: OPTIONS_STALE_DAYS
      })
    }
  }

  // Focus monthly expiry (same rule as the assessment): OI changes and unusual volume.
  const futures = await safe<{ futures?: Array<{ local_symbol: string; expired?: boolean }> }>('futures', {})
  let focus: { future: string; expiry: string; trading_class: string } | null = null
  for (const future of futures?.futures ?? []) {
    if (future.expired) continue
    const expiries = await safe<{ expiries?: Array<{
        expiry: string;
        trading_class: string;
        monthly?: boolean;
        dte?: number;
        latest_snapshot?: unknown
      }> }>(
      'expiries',
      { future: future.local_symbol }
    )
    const pick = expiries?.expiries?.find(e => e.monthly && (e.dte ?? 0) >= 7 && e.latest_snapshot)
    if (pick) {
      focus = { future: future.local_symbol, expiry: pick.expiry, trading_class: pick.trading_class }
      break
    }
  }
  if (focus) {
    const params = { future: focus.future, expiry: focus.expiry, class: focus.trading_class }
    const [overview, movers] = await Promise.all([
      safe<Overview>('overview', params),
      safe<{ rankings?: Record<string, {
          label: string;
          status: string;
          rows: Mover[]
        }> }>(
        'movers',
        {
          ...params,
          metrics: 'oi_increase,oi_decrease,volume_spike',
          limit: '5'
        }
      )
    ])
    const current = overview?.snapshots?.current?.snapshot
    const previousDate = overview?.snapshots?.comparison?.snapshot?.trading_date ?? null
    seen(current?.trading_date)
    const tag = `${focus.future} ${focus.trading_class} ${focus.expiry}`
    const common = {
      source: `Options analytics · ${tag}`,
      link: '/options-flow/oi-volume',
      previousDate,
      currentDate: current?.trading_date ?? null,
      timestamp: current?.captured_at ?? current?.trading_date ?? null,
      staleAfterDays: OPTIONS_STALE_DAYS,
      category: 'options' as const,
      dimension: 'options' as const
    }
    const totalOi = overview?.summary?.total_oi
    if (overview?.changes) {
      for (const [key, label] of [['total_oi', 'Total OI'], ['call_oi', 'Call OI'], ['put_oi', 'Put OI']] as const) {
        const change = overview.changes[key], base = overview.comparison?.[key], now = overview.summary?.[key]
        if (!finite(change) || !finite(base) || !base) continue
        const share = 100 * change / base
        const level = thresholdRule(share, 5)
        items.push({
          ...common,
          id: `options/${key}`,
          title: `${label} · ${tag}`,
          previous: base,
          current: now ?? null,
          change,
          unit: 'contracts',
          previousLabel: num(base, 0),
          currentLabel: num(now, 0),
          changeLabel: `${num(change, 0, true)} (${pct(share)})`,
          score: level ? SEVERITY_SCORE[level] : null,
          basis: level ? [rule(
            level,
            'Rule: |Δ| ≥ 5% vs the previous session (assessment threshold; high ≥ 10%)'
          )!] : [],
          explanation: 'Open interest of the focus monthly expiry vs the previous completed session. OI has no side: it does not show who bought or sold.'
        })
      }
    } else notes.push(`OI changes: no previous-session snapshot for ${tag}`)
    for (const [metric, ranking] of Object.entries(movers?.rankings ?? {})) {
      if (ranking.status !== 'ok') continue
      for (const row of ranking.rows) {
        const strike = `${num(row.strike, row.strike % 1 ? 2 : 0)}${row.right ?? ''}`
        if (metric === 'volume_spike') {
          if (!finite(row.volume_spike) || !finite(row.volume) || row.volume < 100) continue
          const level: Significance | null = row.volume_spike >= 5 ? 'high' : row.volume_spike >= 3 ? 'medium' : null
          items.push({
            ...common,
            id: `options/volume/${strike}`,
            title: `${strike} volume · ${tag}`,
            previous: row.volume_avg,
            current: row.volume,
            change: finite(row.volume_avg) ? row.volume - row.volume_avg : null,
            unit: 'contracts',
            previousLabel: `${num(
              row.volume_avg,
              0
            )} avg`,
            currentLabel: num(
              row.volume,
              0
            ),
            changeLabel: `${num(
              row.volume_spike,
              1
            )}× average`,
            score: level ? SEVERITY_SCORE[level] : null,
            basis: level ? [rule(
              level,
              'Rule: volume ≥ 3× its trailing average (high ≥ 5×), at least 100 contracts'
            )!] : [],
            explanation: 'Unusual volume relative to the strike\'s own trailing average.'
          })
        } else {
          if (!finite(row.oi_change)) continue
          const share = finite(totalOi) && totalOi > 0 ? 100 * row.oi_change / totalOi : null
          const level = thresholdRule(share, 1, 2.5)
          items.push({
            ...common,
            id: `options/oi/${strike}`,
            title: `${strike} OI · ${tag}`,
            previous: row.oi_compare,
            current: row.open_interest,
            change: row.oi_change,
            unit: 'contracts',
            previousLabel: num(row.oi_compare, 0),
            currentLabel: num(row.open_interest, 0),
            changeLabel: `${num(row.oi_change, 0, true)} contracts`,
            score: level ? SEVERITY_SCORE[level] : null,
            basis: level ? [rule(
              level,
              `Rule: |Δ OI| ≥ 1% of the expiry's total OI (high ≥ 2.5%); ${num(
                share,
                2
              )}%`
            )!] : [],
            explanation: 'Largest strike-level open-interest change vs the previous session.'
          })
        }
      }
    }
  } else notes.push('No monthly option expiry with ≥ 7 days to expiry and a snapshot')
  const stale = latest && days(latest, today) > OPTIONS_STALE_DAYS
  return {
    items,
    status: [status(
      'options',
      'Options & volatility',
      '/options-flow/overview',
      !latest ? 'unavailable' : stale ? 'stale' : notes.length ? 'partial' : 'ok',
      latest,
      notes[0] ?? null
    )]
  }
}

// EIA's world oil transit chokepoints and the larger crude exporters; other PortWatch entities stay on /energy/shipping.
const OIL_CHOKEPOINTS = new Set([
  'Strait of Hormuz',
  'Malacca Strait',
  'Suez Canal',
  'Bab el-Mandeb Strait',
  'Oresund Strait',
  'Bosporus Strait',
  'Panama Canal',
  'Cape of Good Hope'
])
const OIL_EXPORTERS = new Set([
  'SAU',
  'IRQ',
  'ARE',
  'KWT',
  'IRN',
  'RUS',
  'NOR',
  'USA',
  'CAN',
  'BRA',
  'KAZ',
  'LBY',
  'NGA',
  'AGO',
  'MEX',
  'GUY',
  'VEN',
  'DZA',
  'TUR',
  'GBR',
  'COL'
])

async function physicalItems(root: string, today: string): Promise<Collected> {
  const items: Draft[] = []
  const pw = await loadPortWatch(root)
  if (!pw.available) return { items, status: [status('portwatch', 'PortWatch shipping', '/energy/shipping', 'unavailable', null, pw.error)] }
  const PHYSICAL_MIN_Z = 1.5  // only statistically meaningful anomalies reach the feed
  const add = (id: string, title: string, last: string, now: number | null | undefined, avg: number | null | undefined, z: number | null | undefined, kind: string, staleReason: string | null) => {
    if (!finite(z) || Math.abs(z) < PHYSICAL_MIN_Z || !finite(now)) return
    items.push({
      id,
      category: 'physical',
      dimension: 'physical',
      title,
      source: 'IMF PortWatch',
      link: '/energy/shipping',
      previous: avg ?? null,
      current: now,
      change: finite(avg) ? now - avg : null,
      unit: 't',
      previousLabel: `${num(avg, 0)} t (30d avg)`,
      currentLabel: `${num(now, 0)} t (7d avg)`,
      changeLabel: `${finite(avg) && avg ? pct(100 * (now - avg) / avg) : '—'} · ${sigma(z)} vs 1Y`,
      previousDate: null,
      currentDate: last,
      timestamp: last,
      score: scoreFromZ(z),
      basis: [{ kind: 'level_zscore', value: z, label: `${sigma(z)}: 7-day ${kind} vs the trailing year (PortWatch)` }],
      explanation: `7-day average ${kind} standardized against the trailing year by PortWatch. Satellite AIS transit estimate of AIS-visible vessels only: AIS-dark movements are not counted, so this is shipping activity, not oil volumes or confirmed supply loss; missing data are not zero.`,
      staleAfterDays: pw.freshness_days,
      staleReason
    })
  }
  for (const entity of pw.entities) {
    if (entity.dataset !== 'chokepoints' || !OIL_CHOKEPOINTS.has(entity.entity_name)) continue
    const l = entity.latest
    add(`physical/${entity.entity_id}`, `${entity.entity_name} tanker transits`, entity.last_date, l.capacity_tanker_7d, l.capacity_tanker_30d, l.capacity_tanker_7d_z1y, 'tanker capacity',
      entity.status === 'lagging' ? `PortWatch reports ${entity.entity_name} as lagging` : null)
  }
  for (const group of pw.groups) {
    if (group.kind !== 'country_export' || !OIL_EXPORTERS.has(group.iso3 || group.group_id.split(':')[1])) continue
    const l = group.latest
    if (!finite(l.export_tanker_7d) || l.export_tanker_7d <= 0) continue
    add(
      `physical/${group.group_id}`,
      `${group.name.replace(
        ' · crude export terminals',
        ''
      )} export proxy`,
      group.last_complete_date,
      l.export_tanker_7d,
      l.export_tanker_30d,
      l.export_tanker_7d_z1y,
      'export tanker capacity',
      null
    )
  }
  // Major disruptions: RED/ORANGE events touching monitored ports or chokepoints, still active.
  for (const event of pw.events) {
    const level: Significance | null = event.alert_level?.toUpperCase() === 'RED' ? 'high' : event.alert_level?.toUpperCase() === 'ORANGE' ? 'medium' : null
    const touches = [event.monitored_ports, event.monitored_chokepoints].filter(Boolean).join(', ')
    const end = (event.to_at || event.from_at || '').slice(0, 10)
    if (!level || !touches || !end || days(end, today) > 2) continue
    items.push({
      id: `physical/event/${event.event_id}`,
      category: 'physical',
      dimension: 'physical',
      title: event.title || event.event_name,
      source: 'PortWatch / GDACS',
      link: '/energy/shipping',
      previous: null,
      current: event.alert_level,
      change: null,
      unit: '',
      previousLabel: '—',
      currentLabel: `${event.alert_level} alert`,
      changeLabel: `New ${event.event_type_label || event.event_type}`,
      previousDate: null,
      currentDate: event.from_at.slice(
        0,
        10
      ),
      timestamp: event.edit_at || event.from_at,
      score: SEVERITY_SCORE[level],
      basis: [severity(level, `${event.alert_level} alert touching monitored ${touches}`)],
      explanation: `${event.severity || event.description || ''}`.slice(0, 240) || 'Disruption alert affecting monitored maritime assets.'
    })
  }
  const latest = pw.dataset_dates.chokepoints?.last_date || null
  const stale = latest && days(latest, today) > pw.freshness_days
  return {
    items,
    status: [status(
      'portwatch',
      'PortWatch shipping',
      '/energy/shipping',
      stale ? 'stale' : 'ok',
      latest,
      `Oil chokepoints and major exporters at |z| ≥ ${PHYSICAL_MIN_Z}`
    )]
  }
}

type CsvRow = Record<string, string>
async function verifiedTable(root: string, source: string, table: string): Promise<CsvRow[]> {
  const manifest = JSON.parse(await readFile(
    resolve(
      root,
      'data/clean',
      source,
      'current.json'
    ),
    'utf8'
  )) as { files: Record<string, {
      path: string;
      sha256: string
    }> }
  const entry = manifest.files[table]
  if (!entry) throw new Error(`${source} ${table} unavailable`)
  const path = resolve(root, entry.path)
  if (!path.startsWith(resolve(root, 'data/clean', source) + sep)) throw new Error('Invalid notice path')
  // Tabular editions are stored datasets (server/datasets.ts); manifests record the SHA-256 of the canonical CSV text.
  const content = await readDatasetText(root, path)
  if (createHash('sha256').update(content, 'utf8').digest('hex') !== entry.sha256) throw new Error(`${source} integrity check failed`)
  const parsed = Papa.parse<CsvRow>(content, { header: true, skipEmptyLines: true })
  if (parsed.errors.length) throw new Error(`Invalid ${source} table`)
  return parsed.data
}

const NOTICE_SOURCES = ['ukmto', 'jmic', 'libya_noc', 'iraq_somo', 'cpc', 'marad']
const CLAIM_SEVERITY: Record<string, Significance> = {
  force_majeure: 'high',
  halted: 'high',
  shut_in: 'high',
  suspended: 'medium',
  reduced: 'medium',
  closed: 'medium',
  disrupted: 'medium',
  resumed: 'low'
}
const NOTICE_DAYS = 14

async function noticeItems(root: string, today: string): Promise<Collected> {
  const items: Draft[] = [], statuses: ChangeSourceStatus[] = []
  const regions = (json: string) => {
    try {
      return (JSON.parse(json) as Array<{ name: string }>).map(r => r.name).join(', ')
    } catch {
      return ''
    }
  }
  try {
    const warnings = await verifiedTable(root, 'nga', 'warnings')
    let latest: string | null = null
    for (const w of warnings) {
      const published = (w.published_at || '').slice(0, 10)
      if (published && (!latest || published > latest)) latest = published
      const level = w.severity === 'high' ? 'high' : w.severity === 'medium' ? 'medium' : null
      if (!level || w.effective_status !== 'active' || !published || days(published, today) > NOTICE_DAYS) continue
      const where = regions(w.region_matches_json)
      items.push({
        id: `notices/nga/${w.record_id}`,
        category: 'notices',
        dimension: 'physical',
        title: `${w.warning_identifier} · ${w.warning_category || 'Navigational warning'}`,
        source: 'NGA Maritime Safety',
        link: '/physical',
        previous: null,
        current: 'active',
        change: null,
        unit: '',
        previousLabel: '—',
        currentLabel: 'Active',
        changeLabel: `New ${w.severity}-severity warning${where ? ` · ${where}` : ''}`,
        previousDate: null,
        currentDate: published,
        timestamp: w.published_at,
        score: SEVERITY_SCORE[level],
        basis: [severity(
          level,
          `NGA severity ${w.severity} (${w.severity_rule || 'source rule'}); market impact ${w.market_impact.replaceAll(
            '_',
            ' '
          )}`
        )],
        explanation: (w.validity_text || w.original_text || '').replace(/\s+/g, ' ').slice(0, 240)
      })
    }
    statuses.push(status('nga', 'NGA navigational warnings', '/physical', 'ok', latest))
  } catch (error) { statuses.push(status('nga', 'NGA navigational warnings', '/physical', 'unavailable', null, failure(error))) }
  let latestClaim: string | null = null
  const missing: string[] = []
  for (const source of NOTICE_SOURCES) {
    let claims: CsvRow[]
    try {
      claims = await verifiedTable(root, source, 'claims')
    } catch {
      missing.push(source)
      continue
    }
    const superseded = new Set(claims.map(c => c.supersedes_revision_id).filter(Boolean))
    for (const claim of claims) {
      const published = (claim.published_at || claim.publication_date || claim.available_at || '').slice(0, 10)
      if (published && (!latestClaim || published > latestClaim)) latestClaim = published
      const level = CLAIM_SEVERITY[claim.claimed_status]
      if (!level || superseded.has(claim.revision_id) || !published || days(published, today) > NOTICE_DAYS) continue
      items.push({
        id: `notices/${source}/${claim.revision_id}`,
        category: 'notices',
        dimension: 'physical',
        title: claim.title || `${source} notice`,
        source: `Official notice · ${source.replace(
          '_',
          ' '
        ).toUpperCase()}`,
        link: '/physical',
        previous: null,
        current: claim.claimed_status,
        change: null,
        unit: '',
        previousLabel: '—',
        currentLabel: claim.claimed_status.replaceAll(
          '_',
          ' '
        ),
        changeLabel: `${claim.claim_type.replaceAll(
          '_',
          ' '
        )}: ${claim.claimed_status.replaceAll(
          '_',
          ' '
        )}`,
        previousDate: null,
        currentDate: published,
        timestamp: claim.published_at || claim.available_at || published,
        score: SEVERITY_SCORE[level],
        basis: [severity(level, `Official claim status "${claim.claimed_status.replaceAll('_', ' ')}"`)],
        explanation: `${(claim.claim_text || '').replace(/\s+/g, ' ').slice(0, 200)} — attributed statement, not verified physical state.`
      })
    }
  }
  statuses.push(status('notices', 'Official disruption notices', '/physical', missing.length === NOTICE_SOURCES.length ? 'unavailable' : missing.length ? 'partial' : 'ok', latestClaim,
    missing.length ? `Not collected: ${missing.join(', ')}` : null))
  return { items, status: statuses }
}

// Assessment ---------------------------------------------------------------------------------------------------
const DIMENSIONS: Array<[AssessmentDimension, string]> = [['supply', 'Supply'], ['demand', 'Demand'], ['inventories', 'Inventories'], ['products', 'Products'],
  ['curve', 'Curve'], ['physical', 'Physical'], ['positioning', 'Positioning'], ['options', 'Options'], ['volatility', 'Volatility'], ['macro', 'Macro']]
type SavedDimension = {
  direction?: string;
  state?: string;
  confidence?: string;
  regime?: string | null;
  regime_label?: string;
  summary?: unknown;
  basis?: unknown
  freshness?: { status?: string; latest_observation?: string | null } | string;
  family_votes?: Record<string, string>
}
type SavedAssessment = { assessment_id: string; as_of?: string; previous_assessment_id?: string | null; methodology_version?: string
  rules?: { market_state?: { volatility?: { important_iv_change_points?: number } } }
  dimensions?: Record<string, SavedDimension>
  overall?: { direction?: string; state?: string; confidence?: string; family_votes?: Record<string, string> }
  changes?: Array<{ dimension: string; input?: string; before: unknown; after: unknown }> }

const object = (value: unknown): value is Record<string, unknown> => !!value && typeof value === 'object' && !Array.isArray(value)

function assessmentItems(saved: SavedAssessment): Draft[] {
  const items: Draft[] = []
  const dims = new Set(DIMENSIONS.map(([name]) => name))
  for (const [index, change] of (saved.changes ?? []).entries()) {
    const { before, after } = change
    if (!object(before) || !object(after) || typeof after.direction !== 'string' || typeof before.direction !== 'string') continue
    const dimension = dims.has(change.dimension as AssessmentDimension) ? change.dimension as AssessmentDimension : null
    const isDimension = !change.input && 'confidence' in after
    const regimeChanged = isDimension && 'regime' in after && before.regime !== after.regime
    if (before.direction === after.direction && !regimeChanged) continue
    if (!isDimension && !after.eligible) continue  // ineligible inputs cannot vote: their label is not a change in evidence
    const level: Significance = isDimension ? 'high' : 'medium'
    const name = (dimension ?? change.dimension).replaceAll('_', ' ')
    const title = isDimension ? `${name[0].toUpperCase()}${name.slice(1)} assessment` : String(after.title ?? change.input)
    const from = regimeChanged ? String(before.regime_label ?? before.regime) : before.direction, to = regimeChanged ? String(after.regime_label ?? after.regime) : after.direction
    items.push({
      id: `assessment/${change.dimension}/${change.input ?? 'dimension'}/${index}`,
      category: 'assessment',
      dimension,
      title,
      source: 'Oil market assessment',
      link: '/oil-market',
      previous: from,
      current: to,
      change: null,
      unit: '',
      previousLabel: from,
      currentLabel: to,
      changeLabel: `${from} → ${to}`,
      previousDate: null,
      currentDate: saved.as_of ?? null,
      timestamp: saved.as_of ?? null,
      score: SEVERITY_SCORE[level],
      basis: [severity(level, isDimension ? 'Dimension classification changed' : 'Eligible input vote changed')],
      explanation: isDimension ? 'Change since the previous saved assessment.' : `${change.dimension} input vote changed since the previous saved assessment${finite(after.percentile) ? ` (percentile ${num(
        after.percentile as number,
        0
      )})` : ''}.`
    })
  }
  return items
}

const text = (value: unknown) => typeof value === 'string' && value ? value : null

function dimensionSummaries(saved: SavedAssessment | null, items: ChangeItem[]): DimensionSummary[] {
  return DIMENSIONS.map(([name, title]) => {
    const d = saved?.dimensions?.[name]
    const freshness = typeof d?.freshness === 'string' ? d.freshness : d?.freshness?.status ?? null
    const latestObservation = typeof d?.freshness === 'object' ? d.freshness.latest_observation ?? null : null
    return {
      name,
      title,
      available: !!d,
      direction: d?.direction ?? null,
      state: d?.state ?? null,
      confidence: d?.confidence ?? null,
      regime: d?.regime_label ?? d?.regime ?? null,
      basis: text(d?.basis) ?? text(d?.summary) ?? (object(d?.summary) ? text(d.summary.current_state) : null),
      freshness,
      latestObservation,
      familyVotes: structuredClone(d?.family_votes ?? {}),
      changes: items.filter(item => item.dimension === name).length,
      link: '/oil-market'
    }
  })
}

// Entry point --------------------------------------------------------------------------------------------------
export async function loadWhatChanged(root: string, loaders: WhatChangedLoaders, { window = 'latest', now = new Date() }: Options = {}, signal?: AbortSignal): Promise<WhatChangedResponse> {
  const today = now.toISOString().slice(0, 10)
  let saved: SavedAssessment | null = null
  let assessmentError: string | null = null
  // Read-only use of the cached assessment (no 17 MB copy); the only objects placed in the response are copied below.
  try {
    saved = await loadOilMarket(root, null, false, true, signal) as SavedAssessment
  } catch (error) {
    assessmentError = failure(error)
  }
  signal?.throwIfAborted()
  const collected = await Promise.all([
    marketItems(root, today), eiaItems(loaders), cotItems(loaders), optionsItems(root, loaders, today, saved?.rules?.market_state?.volatility?.important_iv_change_points, signal), physicalItems(root, today), noticeItems(root, today)
  ].map(p => p.catch((error): Collected => ({ items: [], status: [status('unknown', 'Source', '/', 'unavailable', null, failure(error))] }))))
  signal?.throwIfAborted()
  const drafts = [...collected.flatMap(c => c.items), ...(saved ? assessmentItems(saved) : [])]
  const sources = [
    ...collected.flatMap(c => c.status),
    status(
      'assessment',
      'Oil market assessment',
      '/oil-market',
      saved ? 'ok' : 'unavailable',
      saved?.as_of ?? null,
      assessmentError ?? (saved ? `Methodology ${saved.methodology_version}` : null)
    )
  ]
  const all = drafts.map(draft => finalize(draft, today)).filter(item => inWindow(item, window, today))
  const items = rankItems(all.filter(item => item.significance))
  return {
    generatedAt: now.toISOString(),
    window,
    today,
    thresholds: { ...THRESHOLDS },
    items,
    suppressed: all.length - items.length,
    sources,
    dimensions: dimensionSummaries(saved, items),
    assessment: saved ? {
      id: saved.assessment_id,
      asOf: saved.as_of ?? null,
      previousId: saved.previous_assessment_id ?? null,
      methodology: saved.methodology_version ?? null,
      overall: saved.overall ? { direction: saved.overall.direction ?? null, state: saved.overall.state ?? null, confidence: saved.overall.confidence ?? null,
        familyVotes: structuredClone(saved.overall.family_votes ?? {}) } : null
    } : null
  }
}
