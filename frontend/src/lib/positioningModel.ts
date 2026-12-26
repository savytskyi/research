import type { Columns, DriverGroup, ModelId, ModelScores, PositioningModel, SeriesRow } from '../types/positioningModel'
import { type Reading, share } from './numbers.ts'

// Presentation helpers for the Managed Money Momentum Model panel. No statistics are computed
// here: every number comes from /api/positioning-model; this only decodes, converts units, windows and formats.

export type Unit = 'contracts' | 'mb'
export type WindowId = '1y' | '3y' | '5y' | 'all'

export const ACTUAL_COLOR = '#3b87d9'
export const ESTIMATE_COLOR = '#d06a2a'
export const RESIDUAL_COLOR = '#8b98a8'
export const WINDOWS: Array<{ id: WindowId; label: string; weeks: number | null }> = [
  { id: '1y', label: '1Y', weeks: 52 }, { id: '3y', label: '3Y', weeks: 156 }, { id: '5y', label: '5Y', weeks: 260 }, { id: 'all', label: 'All', weeks: null }
]

export function decodeSeries(columns: Columns<keyof SeriesRow>): SeriesRow[] {
  return columns.rows.map(row => Object.fromEntries(columns.fields.map((f, i) => [f, row[i]])) as unknown as SeriesRow)
}

/** Contracts of 1,000 bbl -> million barrels (the API states the contract size). */
export function convert(value: number | null | undefined, unit: Unit, barrelsPerContract = 1000): number | null {
  if (value == null || !Number.isFinite(value)) return null
  return unit === 'mb' ? value * barrelsPerContract / 1e6 : value
}

const MINUS = '−'
export function signed(text: string, value: number) {
  return value > 0 ? `+${text}` : value < 0 ? `${MINUS}${text.replace(/^-/, '')}` : text
}

export function formatQty(value: number | null | undefined, unit: Unit, sign = false, barrelsPerContract = 1000): string {
  const v = convert(value, unit, barrelsPerContract)
  if (v == null) return '—'
  const text = unit === 'mb' ? `${Math.abs(v).toFixed(1)} mb` : `${Math.abs(v) >= 1000 ? `${(Math.abs(v) / 1000).toFixed(1)}k` : Math.round(Math.abs(v))} contracts`
  return sign ? signed(text, v) : v < 0 ? `${MINUS}${text}` : text
}

export const pct = (value: Reading, digits = 0) => share(value, digits)
export const num = (v: number | null | undefined, digits = 2) => v == null ? '—' : v < 0 ? `${MINUS}${Math.abs(v).toFixed(digits)}` : v.toFixed(digits)
export const pctMove = (v: number | null | undefined, digits = 1) => v == null ? '—' : signed(`${Math.abs(v).toFixed(digits)}%`, v)

export function windowRows<T extends { date: string }>(rows: T[], id: WindowId): T[] {
  const w = WINDOWS.find(x => x.id === id)?.weeks
  return w == null ? rows : rows.slice(-w)
}

export type ChangeRow = {
  date: string; reported: boolean; actual: number | null; estimate: number | null
  band80: [number, number] | null; band95: [number, number] | null; residual: number | null; spot: number
}

/** Weekly change chart: bands are the estimate plus the empirical error quantiles stored with each week. */
export function changeRows(rows: SeriesRow[], unit: Unit, bpc = 1000): ChangeRow[] {
  return rows.filter(r => r.estimate != null || r.change != null).map(r => {
    const c = (v: number | null) => convert(v, unit, bpc)
    const band = (lo: number | null, hi: number | null): [number, number] | null =>
      r.estimate != null && lo != null && hi != null ? [c(r.estimate + lo)!, c(r.estimate + hi)!] : null
    return { date: r.date, reported: r.reported, actual: c(r.change), estimate: c(r.estimate), band80: band(r.lo80, r.hi80),
      band95: band(r.lo95, r.hi95), residual: c(r.residual), spot: r.spot_sessions ?? 0 }
  })
}

export type LevelRow = {
  date: string;
  reported: boolean;
  actual: number | null;
  estimate: number | null;
  band80: [number, number] | null;
  band95: [number, number] | null;
  steps: number | null
}

export function levelRows(rows: SeriesRow[], unit: Unit, bpc = 1000): LevelRow[] {
  const c = (v: number | null) => convert(v, unit, bpc)
  const pair = (lo: number | null, hi: number | null): [number, number] | null => lo != null && hi != null ? [c(lo)!, c(hi)!] : null
  return rows.map(r => ({ date: r.date, reported: r.reported, actual: c(r.net), estimate: c(r.est_net), steps: r.est_steps,
    band80: pair(r.est_net_lo80, r.est_net_hi80), band95: pair(r.est_net_lo95, r.est_net_hi95) }))
}

export const GROUP_LABELS: Record<string, string> = {
  trend_flip: 'Trend direction change', vol_shock: 'Volatility shock', position: 'Published position state'
}
export function groupLabel(group: string) {
  const m = /^mom_(\d+)$/.exec(group)
  return m ? `${m[1]}-session momentum` : GROUP_LABELS[group] ?? group
}

/** Driver bars: each group's share of the largest absolute contribution (for bar widths). */
export function driverBars(groups: DriverGroup[]) {
  const max = Math.max(1e-9, ...groups.map(g => Math.abs(g.contribution)))
  return groups.map(g => ({ ...g, label: groupLabel(g.group), width: Math.abs(g.contribution) / max }))
}

/** Models ranked by out-of-sample RMSE, with the primary flagged. */
export function rankedModels(data: PositioningModel): Array<ModelScores & { primary: boolean; rank: number }> {
  return [...data.evaluation.models].sort((a, b) => a.rmse - b.rmse).map((m, i) => ({ ...m, primary: m.id === data.primary, rank: i + 1 }))
}

export function dmText(data: PositioningModel, id: ModelId) {
  const d = data.evaluation.diebold_mariano[id]
  if (id === data.primary) return 'primary'
  if (!d) return '—'
  const p = `p ${d.p < 0.001 ? '< 0.001' : d.p.toFixed(3)}`
  if (d.p >= 0.05) return `no significant difference · ${p}`
  return `${d.stat < 0 ? 'primary better' : 'primary worse'} · ${p}`
}

/** The newest unpublished week, if any (the nowcast), and a plain-language label for it. */
export function nowcastLabel(data: PositioningModel, unit: Unit) {
  const n = data.nowcast.at(-1)
  if (!n) return null
  if (n.withheld || n.estimate == null) return {
    nowcast: n,
    withheld: true as const,
    text: `Estimate for week to ${n.date} withheld: CL futures feed degraded`
  }
  const b = n.band80
  return {
    nowcast: n,
    estimate: n.estimate,
    withheld: false as const,
    text: `Estimated managed-money change, week to ${n.date}: ${formatQty(n.estimate, unit, true, data.barrels_per_contract)}`
      + (b ? ` (80% band ${formatQty(
        n.estimate + b[0],
        unit,
        true,
        data.barrels_per_contract
      )} to ${formatQty(
        n.estimate + b[1],
        unit,
        true,
        data.barrels_per_contract
      )})` : ''),
  }
}

export function directionWord(d: number | null) {
  return d == null ? '—' : d > 0 ? 'up' : d < 0 ? 'down' : 'flat'
}

/** Domain covering every plotted value and band, padded and symmetric-ish around zero for change charts. */
export function domainOf(values: Array<number | null | undefined | [number, number] | null>, pad = 0.06): [number, number] {
  const flat: number[] = []
  for (const v of values) {
    if (v == null) continue
    if (Array.isArray(v)) flat.push(v[0], v[1])
    else if (Number.isFinite(v)) flat.push(v)
  }
  if (!flat.length) return [0, 1]
  let lo = Math.min(...flat), hi = Math.max(...flat)
  if (lo === hi) {
    lo -= 1
    hi += 1
  }
  const span = hi - lo
  return [lo - span * pad, hi + span * pad]
}
