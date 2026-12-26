import type { Curve, Hypothesis, Market, PositioningResearch, Status, Test } from '../types/positioningResearch'
import { pValue } from './numbers.ts'

// Pure helpers for the COT Positioning Predictability panel.

export const STATUS_STYLE: Record<Status, { label: string; className: string }> = {
  supported: { label: 'Supported', className: 'border-positive/50 bg-positive/10 text-positive' },
  fragile: { label: 'Fragile lead', className: 'border-amber/50 bg-amber/10 text-amber' },
  rejected: { label: 'Not supported', className: 'border-edge bg-slate-800/40 text-muted' },
  insufficient: { label: 'Too few events', className: 'border-edge text-muted' }
}

export const GROUP_LABELS: Record<string, string> = {
  mm: 'Managed Money', sd: 'Swap Dealers', pmpu: 'Producers/Merchants', oth: 'Other Reportables', div: 'Divergences'
}

export const FEATURE_OPTIONS: Array<{ id: string; label: string }> = [
  { id: 'extreme', label: 'Extremes (≥90th / ≤10th pct)' },
  { id: 'z', label: 'Net % OI level' },
  { id: 'd1z', label: '1-week change' },
  { id: 'd4z', label: '4-week change' },
  { id: 'long_z', label: 'Gross longs' },
  { id: 'short_z', label: 'Gross shorts' }
]

export const DIVERGENCE_OPTIONS: Array<{ id: string; label: string; markets: Market[] }> = [
  { id: 'mm_pmpu', label: 'MM vs Producers', markets: ['wti', 'brent'] },
  { id: 'mm_sd', label: 'MM vs Swap Dealers', markets: ['wti', 'brent'] },
  { id: 'mm_oth', label: 'MM vs Other Reportables', markets: ['wti', 'brent'] },
  { id: 'wti_brent', label: 'MM WTI vs Brent', markets: ['wti'] }
]

export interface Selection { market: Market; group: string; feature: string; h: number; side?: 'high' | 'low' }

/** Hypothesis ids for a selection: one continuous id, or the high and low extreme ids. */
export function selectionIds(sel: Selection): { continuous: string | null; high: string | null; low: string | null } {
  const base = sel.group === 'div' ? `${sel.market}.div.${sel.feature.replace(/^extreme:/, '')}` : `${sel.market}.${sel.group}`
  if (sel.group === 'div') {
    return sel.feature.startsWith('extreme:')
      ? { continuous: null, high: `${base}.extreme_high`, low: `${base}.extreme_low` }
      : { continuous: base, high: null, low: null }
  }
  return sel.feature === 'extreme'
    ? { continuous: null, high: `${base}.extreme_high`, low: `${base}.extreme_low` }
    : { continuous: `${base}.${sel.feature}`, high: null, low: null }
}

/** Distribution key for the chart: market, group (or div.<name>) and horizon. */
export function distributionKey(sel: Selection): string {
  const g = sel.group === 'div' ? `div.${sel.feature.replace(/^extreme:/, '')}` : sel.group
  return `${sel.market}.${g}@${sel.h}`
}

/** Inverse of selectionIds: the selection that shows a given test id. */
export function selectionFor(test: Test, hyps: Hypothesis[]): Selection | null {
  const hyp = hyps.find(h => h.id === test.hyp)
  if (!hyp) return null
  const extreme = hyp.kind !== 'continuous'
  const name = hyp.feature.split('.')[1]
  const feature = hyp.group === 'div' ? (extreme ? `extreme:${name}` : name) : (extreme ? 'extreme' : name)
  const selection: Selection = { market: hyp.market, group: hyp.group, feature, h: test.h }
  if (extreme) selection.side = hyp.kind === 'extreme_low' ? 'low' : 'high'
  return selection
}

export function testIndex(data: PositioningResearch): Map<string, Test> {
  return new Map(data.tests.map(t => [t.id, t]))
}

export function hypLabel(data: PositioningResearch, id: string) {
  return data.hypotheses.find(h => h.id === id)?.label ?? id
}

export const pctFmt = (v: number | null | undefined, digits = 1, sign = true) =>
  v == null || !Number.isFinite(v) ? '—' : `${sign && v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v * 100).toFixed(digits)}%`


export const numFmt = (v: number | null | undefined, digits = 2) =>
  v == null || !Number.isFinite(v) ? '—' : `${v < 0 ? '−' : ''}${Math.abs(v).toFixed(digits)}`

/**
 * Hypotheses rejected at every horizon (nothing fragile or supported), with the smallest raw p seen. These are the
 * "rejected hypotheses" list: the popular readings that the data does not support.
 */
export function rejectedHypotheses(data: PositioningResearch) {
  const byHyp = new Map<string, Test[]>()
  for (const t of data.tests) byHyp.set(t.hyp, [...(byHyp.get(t.hyp) ?? []), t])
  const out: Array<{ id: string; label: string; minP: number | null; minQ: number | null; horizons: number }> = []
  for (const [id, tests] of byHyp) {
    const evaluable = tests.filter(t => t.status !== 'insufficient')
    if (!evaluable.length || evaluable.some(t => t.status !== 'rejected')) continue
    const ps = evaluable.map(t => t.insample?.p).filter((p): p is number => p != null)
    const qs = evaluable.map(t => t.q).filter((q): q is number => q != null)
    out.push({ id, label: hypLabel(data, id), minP: ps.length ? Math.min(...ps) : null, minQ: qs.length ? Math.min(...qs) : null, horizons: evaluable.length })
  }
  return out.sort((a, b) => (a.minP ?? 1) - (b.minP ?? 1))
}

/** Ranked tests (server order), optionally limited to a status. */
export function rankedTests(data: PositioningResearch, status?: Status): Test[] {
  const idx = testIndex(data)
  return data.verdict.ranking.map(id => idx.get(id)!).filter(t => t && (!status || t.status === status))
}

/** Box-plot rows (5/25/50/75/95 and mean) for the extreme-bucket distribution chart. */
export function boxRows(data: PositioningResearch, sel: Selection) {
  const d = data.distributions[distributionKey(sel)]
  if (!d) return []
  const lowLabel = `≤ ${data.settings.low}th pct`
  const highLabel = `≥ ${data.settings.high}th pct`
  const neutralLabel = `${data.settings.neutral[0]}–${data.settings.neutral[1]}th pct`
  return ([['low', lowLabel], ['neutral', neutralLabel], ['high', highLabel], ['all', 'All decisions']] as const)
    .map(([key, label]) => ({ key, label, ...d[key] }))
    .filter(r => r.n > 0 && r.quantiles)
    .map(r => ({ key: r.key, label: r.label, n: r.n, mean: r.mean!, median: r.median!, hit: r.hit!, q: r.quantiles! }))
}

/** Shared x-domain (fractions) covering 5th..95th percentiles of every row, padded and symmetric about 0. */
export function boxDomain(rows: Array<{ q: Record<string, number>; mean: number }>): [number, number] {
  if (!rows.length) return [-0.1, 0.1]
  const m = Math.max(...rows.flatMap(r => [Math.abs(r.q['5']), Math.abs(r.q['95']), Math.abs(r.mean)]))
  const pad = m * 1.1 || 0.1
  return [-pad, pad]
}

/** Equity rows for the walk-forward chart, in percent of notional (additive). */
export function curveRows(curve: Curve | null) {
  if (!curve) return []
  return curve.days.map((d, i) => ({ date: d, net: curve.net[i] * 100, gross: curve.gross[i] * 100, longOnly: curve.long_only[i] == null ? null : curve.long_only[i] * 100 }))
}

/** Plain-language statement of one test result. */
export function describeTest(data: PositioningResearch, t: Test): string {
  const i = t.insample
  if (!i) return 'Too few events to evaluate.'
  const hl = data.settings.horizon_labels[String(t.h)]
  const hyp = data.hypotheses.find(h => h.id === t.hyp)
  if (hyp?.kind === 'continuous') {
    return `A one-standard-deviation higher reading was followed by ${pctFmt(
      i.effect,
      2
    )} CL log return over ${hl} on average (p ${pValue(i.p)}, q ${pValue(t.q)} after correction).`
  }
  return `After ${hyp?.kind === 'extreme_high' ? 'extreme-high' : 'extreme-low'} readings (${i.n} decisions, ${i.n_indep} independent), CL returned ${pctFmt(
    i.event?.mean,
    2
  )} over ${hl} against ${pctFmt(
    i.neutral?.mean,
    2
  )} after neutral readings: a difference of ${pctFmt(
    i.diff_neutral,
    2
  )} (p ${pValue(i.p)}, q ${pValue(t.q)}).`
}
