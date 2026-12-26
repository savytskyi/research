import type { Curve, InventoryHedger, Outcome, Regime, Status, Test, WeeklySeries } from '../types/inventoryHedger'
import { fixed, pValue, type Reading } from './numbers.ts'

// Pure helpers for the Inventory Hedger Behaviour panel.

export const STATUS_STYLE: Record<Status, { label: string; className: string }> = {
  supported: { label: 'Supported', className: 'border-positive/50 bg-positive/10 text-positive' },
  fragile: { label: 'Fragile lead', className: 'border-amber/50 bg-amber/10 text-amber' },
  not_supported: { label: 'Not supported', className: 'border-edge bg-slate-800/40 text-muted' },
  insufficient: { label: 'Too few data', className: 'border-edge text-muted' }
}

export const REGIME_COLORS: Record<Regime, string> = {
  tight: '#ff6b6b', excess: '#4cc9f0', normalizing: '#f5b942', divergent: '#b388ff', neutral: '#5b6676'
}

export const KIND_STYLE: Record<string, string> = {
  observed: 'text-positive', derived: 'text-slate-300', latent: 'text-amber', inferred: 'text-amber'
}

export const numFmt = (value: Reading, digits = 2) => fixed(value, digits, '–')

/** Fraction -> signed percent string (0.0123 -> "+1.23%"). */
export function pctFmt(v: number | null | undefined, d = 2): string {
  if (v == null || !Number.isFinite(v)) return '–'
  const x = v * 100
  return `${x > 0 ? '+' : ''}${x.toFixed(d)}%`
}

export function signed(v: number | null | undefined, d = 1, unit = ''): string {
  if (v == null || !Number.isFinite(v)) return '–'
  return `${v > 0 ? '+' : ''}${v.toFixed(d)}${unit}`
}

export const pFmt = (value: Reading) => pValue(value, '–')

export function modelLabel(data: InventoryHedger, model: string[]): string {
  return model.map(f => data.settings.features[f] ?? f).join(' + ')
}

/** Tests of one outcome and horizon, strongest evidence first (status, then in-sample p). */
export function testsFor(data: InventoryHedger, outcome: Outcome, h: number): Test[] {
  const rank: Record<Status, number> = { supported: 0, fragile: 1, not_supported: 2, insufficient: 3 }
  return data.tests.filter(t => t.outcome === outcome && t.h === h)
    .sort((a, b) => rank[a.status] - rank[b.status] || (a.insample?.p ?? 1) - (b.insample?.p ?? 1))
}

/** Effect of a 1-sd move of the (first) feature on the outcome, in percent of notional. */
export function effectPct(t: Test): number | null {
  return t.insample ? t.insample.coefs[0] : null
}

export function checksPassed(t: Test): number {
  return Object.values(t.checks ?? {}).filter(Boolean).length
}

export interface SeriesRow { date: string; [key: string]: number | string | null }

/** Chart rows for chosen keys, thinned to at most ``maxPoints`` (keeps the last row), from ``since`` on. */
export function seriesRows(s: WeeklySeries, keys: Array<keyof WeeklySeries>, since: string | null, maxPoints = 600): SeriesRow[] {
  const idx: number[] = []
  for (let i = 0; i < s.date.length; i++) if (!since || s.date[i] >= since) idx.push(i)
  const step = Math.max(1, Math.ceil(idx.length / maxPoints))
  const picked = idx.filter((_, k) => k % step === 0 || k === idx.length - 1)
  return picked.map(i => {
    const row: SeriesRow = { date: s.date[i] }
    for (const k of keys) row[k as string] = (s[k] as Array<number | string | null>)[i] ?? null
    return row
  })
}

/** Contiguous regime spans [from, to, regime] over chart rows that carry a ``regime`` field (same category axis). */
export function regimeSpans(rows: SeriesRow[]): Array<{ from: string; to: string; regime: Regime }> {
  const out: Array<{ from: string; to: string; regime: Regime }> = []
  let prev: string | null = null
  for (const row of rows) {
    const r = row.regime as Regime | null
    const last = out.at(-1)
    if (r && last && last.regime === r && last.to === prev) last.to = row.date
    else if (r) out.push({ from: row.date, to: row.date, regime: r })
    prev = row.date
  }
  return out
}

export function curveRows(c: Curve): Array<{ date: string; net: number }> {
  return c.days.map((d, i) => ({ date: d, net: c.net[i] * 100 }))
}

/** One-sentence reading of a test for the detail view. */
export function describeTest(data: InventoryHedger, t: Test): string {
  const i = t.insample
  if (!i) return 'Not enough data for this test.'
  const h = data.settings.horizon_labels[String(t.h)]
  const out = data.settings.outcome_labels[t.outcome]
  const dir = i.coefs[0] >= 0 ? 'higher' : 'lower'
  const one = t.model.length === 1
  return `${one ? 'A 1-sd higher' : 'In the joint model, a 1-sd higher'} ${(data.settings.features[t.model[0]] ?? t.model[0]).toLowerCase()} went with ${dir} ${out} returns over ${h} ` +
    `(${pctFmt(i.coefs[0], 3)} per sd, t ${numFmt(i.t[0])}, n ${i.n}, ~${i.n_indep} independent windows, ${i.first.slice(0, 4)}–${i.last.slice(0, 4)}).`
}

export function regimeLabel(data: InventoryHedger, r: Regime | null | undefined): string {
  return r ? data.settings.regime_labels[r] ?? r : 'Unclassified'
}
