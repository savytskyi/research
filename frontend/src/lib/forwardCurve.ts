import { type Reading, signed } from './numbers.ts'

// Forward curve M+0..M+36 (Latest, 1 week ago, 1 month ago) from /api/pricing?curve=forward (pricing/forward_curve.py).
// This module only reshapes the published curves for the chart: rows by tenor, same-contract change bars and tenor-spread
// changes. It prices nothing, ranks nothing and never fills a missing maturity; a null price stays a gap.

export type CurveKey = 'latest' | 'day' | 'week' | 'month'
/** Curves drawn as lines on the forward-curve chart (the 1-session curve is only a change baseline). */
export type LineKey = 'latest' | 'week' | 'month'
export type ChangeKey = 'day' | 'week' | 'month'
export type Capture = 'captured' | 'backfilled'
export type CurveKind = 'captured' | 'reconstructed' | 'mixed'

export type CurvePoint = {
  tenor: number; label: string; contract_id: string; local_symbol: string; con_id: number
  delivery_month: string; expiration_date: string; expires_at?: string | null
  days_to_expiry: number; months_to_expiry: number; session: string
  price: number | null; basis: string | null; fetched_at: string | null; capture: Capture | null; revisions: number | null
  /** Session volume of the bar; 0 = no trade that session (IBKR still reports a close; not a traded price). */
  volume?: number | null
  settlement: number | null; settlement_quality: string | null; settlement_captured_at: string | null
  reason: string | null
}
export type TenorSpread = {
  id: string;
  label: string;
  tenor: number;
  near: string | null;
  far: string | null;
  value: number | null;
  regime: string | null;
  reason: string | null
}
export type CurveMetrics = {
  spreads: TenorSpread[]
  shape: 'backwardation' | 'contango' | 'mixed' | 'flat' | 'unknown'
  front_regime: string | null
  pairs: { backwardation: number; contango: number; flat: number; total: number }
  flip: { tenor: number; near: string; far: string; to: string } | null
  front_to_back: { far: string; tenor: number; value: number; per_month: number } | null
  adjacent: Array<{ near: string; far: string; tenor: number; value: number }>
}
export type Curve = {
  key: CurveKey; label: string; target: string; available: boolean; reason: string | null
  session: string | null; points: CurvePoint[]; metrics: CurveMetrics | null
  front_proven?: boolean; front_note?: string | null; end_reason?: string | null
  kind?: CurveKind | null; captured?: number; backfilled?: number; priced?: number; listed?: number
  settlement_check?: { compared: number; matched: number }
}
export type ChangeStatus = 'ok' | 'no_latest_bar' | 'no_baseline_bar' | 'history_starts_later'
export type ChangeRow = {
  tenor: number;
  label: string;
  contract_id: string;
  local_symbol: string;
  con_id: number;
  delivery_month: string;
  expiration_date: string;
  months_to_expiry: number
  latest: number | null;
  latest_session: string;
  latest_fetched_at: string | null;
  latest_capture: Capture | null
  baseline: number | null;
  baseline_session: string;
  baseline_fetched_at: string | null;
  baseline_capture: Capture | null;
  baseline_tenor: number | null
  change: number | null;
  pct_change: number | null;
  status: ChangeStatus;
  reason: string | null
  /** Session volume and retained settlement of each side (absent in payloads published before they were added). */
  latest_volume?: number | null;
  latest_settlement?: number | null
  baseline_volume?: number | null;
  baseline_settlement?: number | null
}
export type SpreadChange = {
  tenor: number;
  label: string;
  near: string;
  far: string;
  latest: number | null;
  baseline: number | null;
  change: number | null;
  reason: string | null
}
export type SegmentKey = 'front' | 'middle' | 'back'
export type Segment = {
  key: SegmentKey;
  label: string;
  first_tenor: number;
  last_tenor: number;
  listed: number;
  n: number;
  mean: number | null;
  min: number | null;
  max: number | null
}
export type Concentration = {
  segments: Segment[];
  pattern: SegmentKey | 'parallel' | 'twist' | 'flat' | 'insufficient';
  leader: SegmentKey | null;
  missing: SegmentKey[]
}
export type CurveChange = {
  session: string; latest_session: string; rows: ChangeRow[]; spreads: SpreadChange[]
  expired: Array<{ contract_id: string; local_symbol: string; expiration_date: string; baseline: number | null; baseline_tenor: number }>
  concentration: Concentration
  front_to_back: { near: string; far: string; tenor: number; latest: number; baseline: number; change: number } | null
  compared: number; listed: number
}
export type ForwardProduct = {
  product: string;
  name: string;
  unit: string;
  depth: number;
  core_months: number | null;
  max_tenor: number
  available: boolean;
  reason: string | null;
  latest_session?: string
  curves: Curve[]
  changes: Partial<Record<ChangeKey, CurveChange>>
  rolls?: Partial<Record<ChangeKey, { rolled: boolean; from_contract: string | null; to_contract: string }>>
  coverage: {
    first_session: string;
    last_session: string;
    sessions: number;
    contracts_known: number;
    recent: Array<{
      session: string;
      priced: number;
      listed: number;
      kind: CurveKind | null
    }>
  } | null
}
export type ForwardCurvePayload = {
  version: number;
  generatedAt?: string;
  basis?: string;
  maxTenor?: number;
  reason: string | null;
  products: Record<string, ForwardProduct>
}

export const CURVE_KEYS: LineKey[] = ['latest', 'week', 'month']
export const CHANGE_KEYS: ChangeKey[] = ['day', 'week', 'month']
export const CHANGE_SHORT: Record<ChangeKey, string> = { day: '1D', week: '1W', month: '1M' }
export const KIND_LABEL: Record<CurveKind, string> = { captured: 'recorded at the time', reconstructed: 'reconstructed', mixed: 'partly reconstructed' }
export const KIND_TITLE: Record<CurveKind, string> = {
  captured: 'Every bar on this curve was stored by the day after the next CME session: a snapshot recorded at the time.',
  reconstructed: 'Every bar on this curve was requested later from IBKR historical bars (backfill): a reconstruction from that session’s own contract closes, not a snapshot recorded at the time.',
  mixed: 'Some bars were recorded at the time, others backfilled later from IBKR historical bars.'
}

export type TenorRow = {
  tenor: number;
  label: string
} & Partial<Record<CurveKey, number | null>> & {
  points: Partial<Record<CurveKey, CurvePoint>>;
  benchmark?: number | null;
  benchmarkPoint?: CurvePoint
}

export const curveOf = (product: ForwardProduct | null | undefined, key: CurveKey) => product?.curves.find(c => c.key === key) ?? null

/** One row per tenor M+0..M+n across the available line curves (latest, 1W, 1M); a tenor a curve does not list stays undefined, an unpriced one null. */
export function tenorRows(product: ForwardProduct, benchmark?: ForwardProduct | null): TenorRow[] {
  const curves = product.curves.filter(c => c.available && (CURVE_KEYS as CurveKey[]).includes(c.key))
  const bench = benchmark ? curveOf(benchmark, 'latest') : null
  const maxTenor = Math.max(-1, ...curves.map(c => c.points.at(-1)?.tenor ?? -1), ...(bench?.available ? bench.points.map(p => p.tenor) : []))
  const rows: TenorRow[] = []
  for (let tenor = 0; tenor <= maxTenor; tenor++) {
    const row: TenorRow = { tenor, label: `M+${tenor}`, points: {} }
    for (const curve of curves) {
      const point = curve.points.find(p => p.tenor === tenor)
      if (!point) continue
      row[curve.key] = point.price
      row.points[curve.key] = point
    }
    const b = bench?.available ? bench.points.find(p => p.tenor === tenor) : undefined
    if (b) {
      row.benchmark = b.price
      row.benchmarkPoint = b
    }
    rows.push(row)
  }
  return rows
}

export type ChangeBar = {
  tenor: number; label: string
  /** Outright: Latest − Historical close of the same contract. Spread: change of M+k − M+k+1 (same two contracts). */
  change: number | null; spread: number | null
  row: ChangeRow | null; spreadRow: SpreadChange | null
  /** Why there is no outright bar here; 'not_listed' = beyond the latest curve's listed months (nothing collected). */
  status: ChangeStatus | 'not_listed'; reason: string | null
}

/** One entry per maturity of the curve chart (``tenors`` = tenorRows(...).map(r => r.tenor)), so both charts share the
 * maturity axis index by index. A maturity without a comparison keeps change null and says why; nothing is filled. */
export function changeBars(product: ForwardProduct, key: ChangeKey, tenors: number[]): ChangeBar[] {
  const change = product.changes[key]
  const rows = new Map((change?.rows ?? []).map(r => [r.tenor, r]))
  const spreads = new Map((change?.spreads ?? []).map(s => [s.tenor, s]))
  return tenors.map(tenor => {
    const row = rows.get(tenor) ?? null, spreadRow = spreads.get(tenor) ?? null
    return {
      tenor, label: `M+${tenor}`, change: row?.change ?? null, spread: spreadRow?.change ?? null, row, spreadRow,
      status: row ? row.status : 'not_listed',
      reason: row ? row.reason : change ? `M+${tenor} is not listed on the latest curve (no contract collected at this depth yet)` : null
    }
  })
}

/** Bar colour class: rises green, falls red; a missing comparison has no tone (drawn as a gap, never as zero). */
export function changeTone(value: number | null | undefined): 'up' | 'down' | 'flat' | null {
  if (value == null) return null
  return value > 0 ? 'up' : value < 0 ? 'down' : 'flat'
}

/** One row of the WTI vs Brent comparison: a delivery month with each product's contract on that curve (if listed). */
export type DeliveryRow = { month: string; label: string; CL?: number | null; BZ?: number | null; points: Partial<Record<'CL' | 'BZ', CurvePoint>> }

const nextMonth = (m: string) => {
  const y = +m.slice(0, 4), n = +m.slice(5, 7)
  return n === 12 ? `${y + 1}-01` : `${y}-${String(n + 1).padStart(2, '0')}`
}

/** CL and BZ curves (``key``, default latest) on one axis by the contracts' own delivery month, not by M+k rank: CL and
 * BZ expire on different days, so the same rank is a different month. Every month from the first to the last listed on
 * either curve prices gets a row (listed months beyond the last priced one are not drawn); a month a curve does not list
 * stays undefined and an unpriced one inside that span null (drawn as a gap). */
export function deliveryMonthRows(cl: ForwardProduct | null | undefined, bz: ForwardProduct | null | undefined, key: LineKey = 'latest'): DeliveryRow[] {
  const curves = ([['CL', cl], ['BZ', bz]] as const).flatMap(([id, p]) => {
    const c = curveOf(p, key)
    return c?.available ? [[id, c] as const] : []
  })
  const months = curves.flatMap(([, c]) => c.points.filter(p => p.price != null).map(p => p.delivery_month)).filter(Boolean).sort()
  if (!months.length) return []
  const rows: DeliveryRow[] = []
  for (let m = months[0]; m <= months.at(-1)!; m = nextMonth(m)) {
    const row: DeliveryRow = { month: m, label: deliveryMonthText(m), points: {} }
    for (const [id, c] of curves) {
      const p = c.points.find(x => x.delivery_month === m)
      if (p) {
        row[id] = p.price
        row.points[id] = p
      }
    }
    rows.push(row)
  }
  return rows
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
/** Delivery month '2026-12' -> 'Dec 2026' (the contract's own month, not its tenor). */
export function deliveryMonthText(month: string | null | undefined): string {
  const m = /^(\d{4})-(\d{2})/.exec(month ?? '')
  return m && +m[2] >= 1 && +m[2] <= 12 ? `${MONTHS[+m[2] - 1]} ${m[1]}` : month ?? '—'
}

/** The bars' y-axis: a domain that always contains zero (rises above, falls below) and round tick steps. */
export function changeAxis(values: Array<number | null>): { domain: [number, number]; ticks: number[] } {
  const v = values.filter((x): x is number => x != null)
  const lo = Math.min(0, ...v), hi = Math.max(0, ...v)
  if (lo === 0 && hi === 0) return { domain: [-1, 1], ticks: [-1, 0, 1] }
  const raw = (hi - lo) / 4
  const step = [0.01, 0.02, 0.05, 0.1, 0.2, 0.25, 0.5, 1, 2, 2.5, 5, 10, 20, 25, 50].find(s => s >= raw) ?? 100
  const first = Math.floor(lo / step + 1e-9) * step, last = Math.ceil(hi / step - 1e-9) * step
  const ticks: number[] = []
  for (let t = first; t <= last + step / 2; t += step) ticks.push(Math.round(t * 1e6) / 1e6)
  return { domain: [ticks[0], ticks.at(-1)!], ticks }
}

/** Maturity ticks shared by the curve and change charts: every month up to M+12, every 3 to M+18, else every 6. */
export function maturityTicks(maxTenor: number): number[] {
  const step = maxTenor <= 12 ? 1 : maxTenor <= 18 ? 3 : 6
  return Array.from({ length: Math.floor(maxTenor / step) + 1 }, (_, i) => i * step)
}

/** Listed-contract notation used across Market Pulse, Market Structure and Pricing: the same contract under three names. */
export const MATURITY_NOTATION = 'M+0 = M1 = CL1 (prompt) · M+1 = M2 = CL2 (next delivery month)'
/** "M1 / CL1" for M+0: the other two names of a forward-curve tenor (contract identities are unchanged). */
export const maturityAlias = (tenor: number, root = 'CL') => `M${tenor + 1} / ${root}${tenor + 1}`

const SEGMENT_RANGE = (s: Segment) => `M+${s.first_tenor}–M+${s.last_tenor}`
/** Target maturities of a segment within the configured depth (M+0..M+maxTenor). */
export const segmentTarget = (s: {
  first_tenor: number;
  last_tenor: number
}, maxTenor: number) => Math.max(
  0,
  Math.min(
    s.last_tenor,
    maxTenor
  ) - s.first_tenor + 1
)
const segText = (s: Segment, maxTenor?: number) => {
  const target = maxTenor == null ? null : segmentTarget(s, maxTenor)
  const of = target != null ? `${s.n} of ${target} target maturities` : `${s.n} contract${s.n === 1 ? '' : 's'}`
  return s.mean == null ? `${s.label.toLowerCase()} (${SEGMENT_RANGE(s)}) not compared${s.listed ? '' : ': not collected yet'}`
    : `${s.label.toLowerCase()} ${usd(s.mean, true)} avg (${SEGMENT_RANGE(s)}, ${of})`
}

/**
 * Where along the curve the same-contract repricing sits, in one sentence (classification is pricing/forward_curve.py).
 * With ``maxTenor`` the counts are against the configured target per segment, and a conclusion drawn while the middle
 * or back is only partly compared is qualified with the maturities it actually rests on.
 */
export function concentrationText(c: Concentration | null | undefined, maxTenor?: number): string {
  if (!c) return 'No comparison available.'
  const have = c.segments.filter(s => s.mean != null)
  const detail = c.segments.map(s => segText(s, maxTenor)).join('; ')
  const partial = maxTenor == null ? [] : c.segments.filter(s => s.n < segmentTarget(s, maxTenor))
  const deepest = Math.max(-1, ...have.map(s => s.first_tenor + s.n - 1))
  const qualifier = partial.length && c.pattern !== 'insufficient'
    ? ` Partial coverage: ${partial.map(s => `${s.label.toLowerCase()} ${s.n} of ${segmentTarget(
      s,
      maxTenor!
    )}`).join(', ')} target maturities compared, so this describes M+0–M+${deepest} only${partial.some(s => s.n === 0) ? ', not the whole curve' : ''}.`
    : ''
  switch (c.pattern) {
    case 'insufficient': return `Too few compared maturities to locate the repricing: ${detail}.`
    case 'flat': return `Little repricing: no compared segment moved 5¢ on average (${detail}).${qualifier}`
    case 'parallel': return `Broadly parallel ${have.every(s => (s.mean ?? 0) < 0) ? 'fall' : 'rise'} across the compared segments: ${detail}.${qualifier}`
    case 'twist': {
      const up = have.filter(s => (s.mean ?? 0) >= 0.05).map(s => s.label.toLowerCase()), down = have.filter(s => (s.mean ?? 0) <= -0.05).map(s => s.label.toLowerCase())
      return `Twist: ${down.join(' and ')} down while ${up.join(' and ')} up: ${detail}.${qualifier}`
    }
    default: {
      const lead = c.segments.find(s => s.key === c.pattern)!
      return `Concentrated at the ${lead.label.toLowerCase()} of the compared curve (${(lead.mean ?? 0) < 0 ? 'falling' : 'rising'} most): ${detail}.${qualifier}`
    }
  }
}

export type ChangeMode = 'outright' | 'spread'
export type SegmentCoverage = { key: SegmentKey; label: string; first: number; last: number; target: number; listed: number; compared: number }
/**
 * Comparison coverage of one change window, kept apart by kind:
 *  - target: configured maturities (M+0..M+max_tenor), or adjacent pairs M+k/M+k+1 in spread mode;
 *  - listed / priced: maturities on the latest curve and those with a price;
 *  - available: what can be compared right now (priced latest maturities; adjacent pairs with both months priced);
 *  - compared: with a valid same-contract historical comparison;
 *  - historicalOnly: maturities present on a historical line curve but absent from the latest one (kept, not hidden).
 */
export type CurveCoverage = {
  mode: ChangeMode; target: number; listed: number; priced: number; available: number; compared: number
  latestLast: number | null
  historicalOnly: Array<{ key: CurveKey; label: string; session: string | null; tenors: number[] }>
  segments: SegmentCoverage[]
}

const DEFAULT_SEGMENTS: Array<{ key: SegmentKey; label: string; first_tenor: number; last_tenor: number }> = [
  {
    key: 'front',
    label: 'Front',
    first_tenor: 0,
    last_tenor: 5
  },
  {
    key: 'middle',
    label: 'Middle',
    first_tenor: 6,
    last_tenor: 17
  },
  {
    key: 'back',
    label: 'Back',
    first_tenor: 18,
    last_tenor: 36
  }
]

export function curveCoverage(product: ForwardProduct, key: ChangeKey, mode: ChangeMode = 'outright'): CurveCoverage {
  const latest = curveOf(product, 'latest')
  const points = latest?.available ? latest.points : []
  const change = product.changes[key]
  const maxTenor = product.max_tenor
  const latestTenors = new Set(points.map(p => p.tenor))
  const priced = points.filter(p => p.price != null)
  const pricedTenors = new Set(priced.map(p => p.tenor))
  const segments = (change?.concentration.segments ?? DEFAULT_SEGMENTS)
  const historicalOnly = CURVE_KEYS.filter(k => k !== 'latest').flatMap(k => {
    const c = curveOf(product, k)
    const tenors = c?.available ? c.points.filter(p => !latestTenors.has(p.tenor)).map(p => p.tenor) : []
    return tenors.length ? [{ key: k as CurveKey, label: c!.label, session: c!.session, tenors }] : []
  })
  if (mode === 'spread') {
    // A spread needs both adjacent months: pairs are indexed by their near month k (k = 0..max_tenor − 1).
    const pairs = [...pricedTenors].filter(t => pricedTenors.has(t + 1))
    const comparedPairs = new Set((change?.spreads ?? []).filter(s => s.change != null).map(s => s.tenor))
    return {
      mode, target: maxTenor, listed: points.length, priced: priced.length, available: pairs.length, compared: comparedPairs.size,
      latestLast: points.at(-1)?.tenor ?? null, historicalOnly,
      segments: segments.map(s => {
        const last = Math.min(s.last_tenor, maxTenor - 1)
        const within = (t: number) => t >= s.first_tenor && t <= last
        return { key: s.key, label: s.label, first: s.first_tenor, last, target: Math.max(0, last - s.first_tenor + 1),
          listed: pairs.filter(within).length, compared: [...comparedPairs].filter(within).length }
      })
    }
  }
  const comparedTenors = new Set((change?.rows ?? []).filter(r => r.change != null).map(r => r.tenor))
  return {
    mode, target: maxTenor + 1, listed: points.length, priced: priced.length, available: priced.length, compared: comparedTenors.size,
    latestLast: points.at(-1)?.tenor ?? null, historicalOnly,
    segments: segments.map(s => {
      const last = Math.min(s.last_tenor, maxTenor)
      const within = (t: number) => t >= s.first_tenor && t <= last
      return { key: s.key, label: s.label, first: s.first_tenor, last, target: segmentTarget(s, maxTenor),
        listed: [...latestTenors].filter(within).length, compared: [...comparedTenors].filter(within).length }
    })
  }
}

/** "12 of 37 target maturities · 12 of 12 currently available contracts compared" (or adjacent spreads in spread mode). */
export function coverageText(c: CurveCoverage): string {
  return c.mode === 'spread'
    ? `${c.compared} of ${c.target} target adjacent spreads · ${c.compared} of ${c.available} currently available spreads compared`
    : `${c.compared} of ${c.target} target maturities · ${c.compared} of ${c.available} currently available contracts compared`
}

/** Segment chip footnote: compared against the segment's target, then what the latest curve lists there. */
export function segmentCoverageText(s: SegmentCoverage, mode: ChangeMode): string {
  const unit = mode === 'spread' ? 'target spreads' : 'target maturities'
  if (!s.listed) return `0 of ${s.target} ${unit} compared · not collected yet`
  return `${s.compared} of ${s.target} ${unit} compared${s.listed < s.target ? ` · ${s.listed} ${mode === 'spread' ? 'available' : 'listed on the latest curve'}` : ''}`
}

/** The slope view in words: front-to-back spread of the same two contracts then and now. */
export function spreadChangeText(change: CurveChange | null | undefined, maxTenor?: number): string {
  const f = change?.front_to_back
  if (!f) return 'Calendar spreads: M+0 or a deeper maturity has no comparison, so the slope change is unknown.'
  const depth = maxTenor != null && f.tenor < maxTenor ? ` M+${f.tenor} is the deepest compared month, not the configured M+${maxTenor}.` : ''
  const was = f.baseline, now = f.latest
  const what = was >= 0 && now >= 0 ? (f.change >= 0 ? 'backwardation steepened' : 'backwardation flattened')
    : was < 0 && now < 0 ? (f.change >= 0 ? 'contango narrowed' : 'contango deepened')
    : now >= 0 ? 'flipped from contango into backwardation' : 'flipped from backwardation into contango'
  return `Calendar spread ${f.near} − ${f.far} (M+0 − M+${f.tenor}, same contracts): ${usd(
    was,
    true
  )} → ${usd(
    now,
    true
  )}, ${usd(
    f.change,
    true
  )}: ${Math.abs(f.change) < 0.005 ? 'unchanged' : what}.${depth}`
}

/** "2026-11-12 close · stored 2026-11-13 02:15 UTC (recorded)" for one side of a comparison. */
export function observationText(session: string, fetchedAt: string | null, capture: Capture | null): string {
  const stored = fetchedAt ? ` · stored ${fetchedAt.slice(0, 16).replace('T', ' ')} UTC` : ''
  return `${session} close${stored}${capture ? ` (${capture === 'captured' ? 'recorded at the time' : 'backfilled later'})` : ''}`
}

export const pct = (value: Reading, digits = 2) => signed(value, digits, '%')

export type SpreadRow = {
  id: string;
  label: string;
  tenor: number;
  latest: TenorSpread | null;
  week: TenorSpread | null;
  month: TenorSpread | null;
  weekChange: number | null;
  monthChange: number | null
}

/** M+0 − M+k for the latest curve and its change by tenor vs 1W / 1M (the contracts may differ after a roll). */
export function spreadRows(product: ForwardProduct): SpreadRow[] {
  const get = (key: CurveKey) => curveOf(product, key)?.metrics?.spreads ?? []
  const latest = get('latest'), week = get('week'), month = get('month')
  return latest.filter(s => s.value != null || s.tenor <= product.max_tenor).map(s => {
    const w = week.find(x => x.id === s.id) ?? null, m = month.find(x => x.id === s.id) ?? null
    const diff = (other: TenorSpread | null) => s.value != null && other?.value != null ? round(s.value - other.value) : null
    return { id: s.id, label: s.label, tenor: s.tenor, latest: s, week: w, month: m, weekChange: diff(w), monthChange: diff(m) }
  }).filter(r => r.latest?.value != null || r.week?.value != null || r.month?.value != null)
}

const round = (v: number) => Math.round(v * 1e6) / 1e6

/** Plain-language structure: positive M+0 − M+k = backwardation (prompt above deferred), negative = contango. */
export function structureText(metrics: CurveMetrics | null | undefined): string {
  if (!metrics || metrics.shape === 'unknown') return 'Structure unknown: fewer than two priced adjacent months.'
  const { pairs, flip, shape } = metrics
  if (shape === 'backwardation') return `Backwardation across the curve: all ${pairs.total} priced adjacent months slope down.`
  if (shape === 'contango') return `Contango across the curve: all ${pairs.total} priced adjacent months slope up.`
  if (shape === 'flat') return 'Flat: adjacent months are within half a cent.'
  const front = metrics.front_regime === 'backwardation' ? 'backwardated' : metrics.front_regime === 'contango' ? 'in contango' : 'flat'
  return `Mixed: prompt ${front}${flip ? `, turning to ${flip.to} from ${flip.near}–${flip.far} (M+${flip.tenor}→M+${flip.tenor + 1})` : ''}; ${pairs.backwardation} of ${pairs.total} adjacent pairs backwardated, ${pairs.contango} in contango.`
}

export const usd = (v: number | null | undefined, signed = false, digits = 2) =>
  v == null ? '—' : `${signed && v > 0 ? '+' : v < 0 ? '−' : ''}$${Math.abs(v).toFixed(digits)}`

/** Which curves to say something about: unavailable ones, depth limits, unproven fronts, reconstructed history. */
export function curveNotes(product: ForwardProduct): string[] {
  const notes: string[] = []
  for (const c of product.curves) {
    if (!c.available) {
      notes.push(`${c.label}: ${c.reason}`)
      continue
    }
    if (c.session && c.session !== c.target && c.key !== 'latest') notes.push(`${c.label}: target ${c.target} was not a stored session; using ${c.session}, the newest session on or before it.`)
    if (c.front_note) notes.push(`${c.label} (${c.session}): ${c.front_note}.`)
  }
  const latest = curveOf(product, 'latest')
  if (latest?.available && latest.end_reason) notes.push(`Depth: ${latest.end_reason}.`)
  const missing = latest?.points.filter(p => p.price == null) ?? []
  if (missing.length) notes.push(`Latest curve: ${missing.length} listed month${missing.length > 1 ? 's' : ''} without a bar (${missing.slice(
    0,
    4
  ).map(p => p.reason).join('; ')}${missing.length > 4 ? '; …' : ''}). Gaps are not filled.`)
  for (const key of CHANGE_KEYS) {
    const roll = product.rolls?.[key]
    if (roll?.rolled) notes.push(`Front roll since ${curveOf(
      product,
      key
    )?.label.toLowerCase()}: ${roll.from_contract} → ${roll.to_contract}. Tenors compare different contracts; change bars compare identical contracts.`)
  }
  return notes
}

/** Liquidity of one stored close: traded (volume > 0), no_trades (volume 0: IBKR's close without a trade, kept as a
 * price, never dropped) or unknown (volume not reported). A missing price has no liquidity: it is a gap. */
export type Liquidity = 'traded' | 'no_trades' | 'unknown'
export function liquidity(price: number | null | undefined, volume: number | null | undefined): Liquidity | null {
  if (price == null) return null
  return volume == null ? 'unknown' : volume > 0 ? 'traded' : 'no_trades'
}

/** Price basis from the metadata the curve carries (volume and the retained settlement of the same contract/session):
 * settlement = the bar close equals the retained settlement; differs = a retained settlement exists and the close is not
 * it; settlement_basis = a traded completed-session bar close (the settlement basis, no settlement retained to confirm);
 * indicative = a close without a trade (volume 0) and no retained settlement to confirm it; unconfirmed = volume unknown. */
export type PriceBasis = 'settlement' | 'differs' | 'settlement_basis' | 'indicative' | 'unconfirmed'
export const BASIS_LABEL: Record<PriceBasis, string> = {
  settlement: 'settlement (bar close = retained settlement)',
  differs: 'bar close, differs from the retained settlement',
  settlement_basis: 'settlement-basis close (traded session)',
  indicative: 'indicative close: no trades this session (volume 0)',
  unconfirmed: 'bar close (volume not reported)',
}
export function priceBasis(price: number | null | undefined, volume: number | null | undefined, settlement: number | null | undefined): PriceBasis | null {
  if (price == null) return null
  if (settlement != null) return Math.abs(settlement - price) < 0.005 ? 'settlement' : 'differs'
  const l = liquidity(price, volume)
  return l === 'traded' ? 'settlement_basis' : l === 'no_trades' ? 'indicative' : 'unconfirmed'
}

/** A change bar is flagged when either compared close had no trades (volume 0); both prices are still compared. */
export function changeLiquidity(row: ChangeRow | null | undefined): { flagged: boolean; sides: string[] } {
  if (!row || row.change == null) return { flagged: false, sides: [] }
  const sides = [
    row.latest_volume === 0 ? `current ${row.latest_session}` : null,
    row.baseline_volume === 0 ? `comparison ${row.baseline_session}` : null
  ].filter((s): s is string => s != null)
  return { flagged: sides.length > 0, sides }
}

/** Tooltip lines for one point: contract, last trade day, session observed, price basis and how it was obtained. */
export function pointDetail(p: CurvePoint): string[] {
  const lines = [`${p.contract_id} (${p.local_symbol}) · delivery ${p.delivery_month}`,
    `Last trade ${p.expiration_date} · ${p.days_to_expiry} days (${p.months_to_expiry.toFixed(1)} months) to expiry`]
  if (p.price == null) return [...lines, `No price: ${p.reason ?? 'no bar'}`]
  lines.push(`Session ${p.session} close ${usd(p.price)} · ${p.capture === 'captured' ? 'recorded' : 'backfilled'} ${p.fetched_at?.slice(
    0,
    16
  ).replace(
    'T',
    ' '
  )} UTC`)
  if (p.settlement != null) lines.push(`Settlement ${usd(p.settlement)} (${p.settlement_quality ?? 'settlement'})${Math.abs(p.settlement - p.price) >= 0.005 ? ' ≠ bar close' : ' = bar close'}`)
  lines.push(`Basis: ${BASIS_LABEL[priceBasis(
    p.price,
    p.volume,
    p.settlement
  )!]}${p.volume != null && p.volume > 0 ? ` · volume ${p.volume.toLocaleString('en-US')}` : ''}`)
  // An indicative basis already says "no trades"; a settlement-confirmed close of a session without trades says it here.
  if (p.volume === 0 && p.settlement != null) lines.push('No trades this session (volume 0): the close is the settlement, not a traded price')
  if (p.revisions) lines.push(`Revised by IBKR ${p.revisions}×`)
  return lines
}
