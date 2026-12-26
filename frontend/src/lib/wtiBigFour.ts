import type { WtiBigFour, WtiBigFourPoint, WtiBigFourVariant } from '../../shared/types/inventoryIntel.ts'
import { ordinal } from '../../shared/lib/format.ts'
import { fixed, type Reading, signed } from './numbers.ts'
export { ordinal }

// Presentation helpers for the WTI price vs U.S. Big Four inventories scatter on Market Pulse. The
// monthly alignment, the fit and every statistic come from /api/inventory-intel/wti_big_four
// (inventory_intel/wti_big_four.py); this only picks axis ranges and formats values.

/**
 * Muted blue history, the red latest point and a neutral fitted curve (dark surface #10161f). History dots are not
 * green: green #2ea043 against red #e5534b is ΔE 3 under deuteranopia, blue #3b82c4 is ΔE 18 (dataviz validator).
 * The latest point also differs in size, ring and direct label, so identity never rests on colour alone.
 */
export const DOT_COLOR = '#3b82c4'
export const LATEST_COLOR = '#e5534b'
export const CURVE_COLOR = '#cbd5e1'

/** The fitted value is a description of past co-movement, never called fair value. */
export const IMPLIED_LABEL = 'Historical inventory-implied price'

export const DEFAULT_VARIANT = 'big4_incl_spr'

export type ScatterPoint = WtiBigFourPoint & { outlier: boolean }

/** Monthly points with the model's outlier flag (flagged months stay in the fit and on the chart). */
export function scatterPoints(variant: WtiBigFourVariant): ScatterPoint[] {
  const flagged = new Set((variant.model?.outliers ?? []).map(o => o.month))
  return (variant.monthly ?? []).map(p => ({ ...p, outlier: flagged.has(p.month) }))
}

/** [lo, hi] rounded outward to `step`, covering every value given (monthly, latest and the curve). */
export function niceDomain(values: number[], step: number): [number, number] {
  const finite = values.filter(Number.isFinite)
  if (!finite.length) return [0, step]
  // Round the step count first so 1.6 / 0.1 = 16.000000000000004 does not add a step.
  const steps = (v: number) => Number((v / step).toFixed(9))
  const lo = Number((Math.floor(steps(Math.min(...finite))) * step).toFixed(9))
  const hi = Number((Math.ceil(steps(Math.max(...finite))) * step).toFixed(9))
  return lo === hi ? [lo - step, hi + step] : [lo, hi]
}

export function ticks([lo, hi]: [number, number], step: number) {
  const out: number[] = []
  for (let v = lo; v <= hi + step / 1e6; v += step) out.push(Number(v.toFixed(6)))
  return out
}

/** Axis ranges: stocks in 0.1 bn bbl steps, price in $20 steps, always including any negative price. */
export function domains(variant: WtiBigFourVariant) {
  const points = [...(variant.monthly ?? []), ...(variant.latest ? [variant.latest] : [])]
  const curve = variant.curve ?? []
  return {
    x: niceDomain([...points.map(p => p.stocks), ...curve.map(c => c.stocks)], 0.1),
    y: niceDomain([0, ...points.map(p => p.price), ...curve.map(c => c.price)], 20)
  }
}

const sign = (x: number) => x < 0 ? '−' : x > 0 ? '+' : ''
export const usd = (v: number | null | undefined, signed = false) => v == null || !Number.isFinite(v) ? '—'
  : `${signed ? sign(v) : v < 0 ? '−' : ''}$${Math.abs(v).toFixed(2)}`
/** Billion barrels with three decimals (1.047). */
export const bn = (value: Reading) => fixed(value, 3)
export const pct = (value: Reading, digits = 1) => signed(value, digits, '%')

type CurvePoint = { stocks: number; price: number }

/**
 * The fitted curve split at the sample's stock range: `fitted` covers x_min..x_max, `extrapolated` holds the parts the
 * curve is extended over to reach the latest point (drawn dashed). Edge points come from the model itself, e^(a + b·x).
 */
export function curveSegments(variant: WtiBigFourVariant): { fitted: CurvePoint[]; extrapolated: CurvePoint[][] } {
  const curve = variant.curve ?? [], m = variant.model
  if (!m) return { fitted: curve, extrapolated: [] }
  const at = (stocks: number) => ({ stocks, price: Math.exp(m.a + m.b * stocks) })
  const below = curve.filter(c => c.stocks < m.x_min), above = curve.filter(c => c.stocks > m.x_max)
  const inside = curve.filter(c => c.stocks >= m.x_min && c.stocks <= m.x_max)
  const fitted = [...(below.length ? [at(m.x_min)] : []), ...inside, ...(above.length ? [at(m.x_max)] : [])]
  const extrapolated = [below.length ? [...below, at(m.x_min)] : [], above.length ? [at(m.x_max), ...above] : []].filter(seg => seg.length)
  return { fitted, extrapolated }
}

/** Where the latest stock level sits against the fitted sample's range. */
export function rangeNote(variant: WtiBigFourVariant) {
  const { latest, model } = variant
  if (!latest || !model) return null
  if (latest.in_sample_range) {
    // Within the nearest tenth of the range from an edge, few months support the curve and the fit's error grows.
    const near = (model.x_max - model.x_min) * 0.1
    if (latest.stocks - model.x_min <= near) return `inside the fitted sample range but near its minimum (${bn(model.x_min)} bn bbl), where few months support the curve`
    if (model.x_max - latest.stocks <= near) return `inside the fitted sample range but near its maximum (${bn(model.x_max)} bn bbl), where few months support the curve`
    return 'inside the fitted sample range'
  }
  const side = latest.stocks < model.x_min ? 'below the sample minimum' : 'above the sample maximum'
  const edge = latest.stocks < model.x_min ? model.x_min : model.x_max
  return `${side} (${bn(edge)} bn bbl): the model value is an extrapolation`
}

/**
 * The other SPR definition's latest residual when its sign differs from this one's, so the panel does not present one
 * definition's gap as unambiguous. Null when either is unavailable or both point the same way.
 */
export function otherVariantSign(data: WtiBigFour, variant: WtiBigFourVariant) {
  const own = variant.latest?.residual_pct
  const other = data.variants.find(v => v.id !== variant.id && v.available && v.latest?.residual_pct != null)
  const theirs = other?.latest?.residual_pct
  if (own == null || theirs == null || !Number.isFinite(own) || !Number.isFinite(theirs) || Math.sign(own) === Math.sign(theirs) || own === 0 || theirs === 0) return null
  return `${other!.includes_spr ? 'Including' : 'Excluding'} SPR the latest residual is ${pct(theirs)}, the opposite sign: the gap depends on the definition`
}

/** Whether any non-positive spot session is a sampled month-end price (then it is plotted and listed as excluded). */
export function nonPositiveNote(data: WtiBigFour, variant: WtiBigFourVariant) {
  const sampled = new Set((variant.monthly ?? []).map(p => p.price_date))
  const hit = data.price.non_positive.filter(p => sampled.has(p.date))
  return hit.length ? `month-end ${hit.map(p => p.date).join(', ')} ${hit.length > 1 ? 'are' : 'is'} plotted and left out of the log fit`
    : 'none is a month-end session, so no fitted month is affected'
}

export type ResidualPoint = { month: string; pct: number; price: number; model: number; latest: boolean; price_date: string }

/**
 * Residual % over time without look-ahead: each completed month against the fit on earlier months only (rt_*), then
 * the latest point against the fit on every completed month. Months before the first real-time fit are left out.
 */
export function residualSeries(variant: WtiBigFourVariant): ResidualPoint[] {
  const out: ResidualPoint[] = (variant.monthly ?? []).filter(p => p.rt_residual_pct != null && p.rt_model != null)
    .map(p => ({ month: p.month, pct: p.rt_residual_pct!, price: p.price, model: p.rt_model!, latest: false, price_date: p.price_date }))
  const l = variant.latest
  if (l && out.length) out.push({ month: l.month, pct: l.residual_pct, price: l.price, model: l.model, latest: true, price_date: l.price_date })
  return out
}

/** Symmetric residual axis (zero in the middle) and a tick step that gives at most five round ticks. */
export function residualAxis(points: ResidualPoint[]): { domain: [number, number]; step: number } {
  const max = Math.max(10, ...points.map(p => Math.abs(p.pct)).filter(Number.isFinite))
  const step = max <= 20 ? 10 : max <= 40 ? 20 : 40
  const edge = Math.ceil(max / step) * step
  return { domain: [-edge, edge], step }
}

/** The percentile tile: value and an honest note on how much independent history stands behind it. */
export function percentileText(variant: WtiBigFourVariant): { value: string; note: string } {
  const p = variant.latest?.percentile
  if (!p) return { value: '—', note: 'no latest observation' }
  if (!p.meaningful || p.value == null) return { value: 'not shown', note: p.reason ?? 'too little independent history' }
  const since = variant.realtime ? ` since ${variant.realtime.start}` : ''
  return {
    value: ordinal(p.value),
    note: `of ${p.n} real-time monthly residuals${since}; only ~${Math.round(p.effective_n ?? 0)} independent (ρ ${p.lag1_autocorrelation?.toFixed(2) ?? '—'}), so a coarse rank`
  }
}
