import type { ChinaBalanceRow } from '../../shared/types/inventoryIntel'

// China Crude Balance drill-down on Market Pulse. Every value comes from inventory_intel/china_balance.py;
// this file only windows, labels and accumulates. A gap is never bridged: the cumulative line restarts after it.

/** Labels shared by the panel and the /china-trade page; tests guard the wording against overstating the data. */
export const LABELS = {
  imports: 'Crude imports · GACC',
  production: 'Domestic crude production · NBS',
  throughput: 'Refinery crude processing · NBS',
  exports: 'Crude exports · JODI',
  residual: 'Implied stock change (model residual)',
  cumulative: 'Cumulative model residual',
  chip: 'Model residual, not reported inventory',
  /** JODI China refinery intake: since 2021 it equals production + imports − exports, so it is not a measurement. */
  jodiIntake: 'JODI China refinery intake (calculated by JODI from production + imports − exports; not measured runs)'
} as const

export const SPANS = ['12M', '24M', '36M', 'All'] as const
export type Span = typeof SPANS[number]
const SPAN_MONTHS: Record<Span, number | null> = { '12M': 12, '24M': 24, '36M': 36, All: null }

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

/** 'Mar 2026', or 'Jan–Feb 2026' for a combined release. */
export function periodLabel(row: Pick<ChinaBalanceRow, 'period' | 'kind'>) {
  const year = row.period.slice(0, 4)
  if (row.kind === 'jan_feb_combined') return `Jan–Feb ${year}`
  return `${MONTHS[Number(row.period.slice(5, 7)) - 1]} ${year}`
}

const monthIndex = (iso: string) => Number(iso.slice(0, 4)) * 12 + Number(iso.slice(5, 7)) - 1

/** Rows whose first month lies within the last `span` calendar months ending at the last row's end month. */
export function spanRows(rows: ChinaBalanceRow[], span: Span) {
  const months = SPAN_MONTHS[span]
  if (months == null || !rows.length) return rows
  const first = monthIndex(rows.at(-1)!.end) - months + 1
  return rows.filter(r => monthIndex(r.start) >= first)
}

export type CumulativePoint = { period: string; cumulative: number | null; restarted: boolean }

/** Running sum of residual volumes (million bbl) from zero at the window start. A period without a residual breaks
 * the line, and the sum restarts from zero after it (`restarted`); nothing is filled or counted as zero. */
export function cumulative(rows: ChinaBalanceRow[]): CumulativePoint[] {
  let total: number | null = null, broken = false
  return rows.map(r => {
    if (r.residual_mb == null) {
      if (total != null) broken = true
      total = null
      return { period: r.period, cumulative: null, restarted: false }
    }
    const restarted = total == null && broken
    total = (total ?? 0) + r.residual_mb
    return { period: r.period, cumulative: total, restarted }
  })
}

/** Sum of residual volumes over a window, or null with the reason when any period in it lacks a residual. */
export function windowTotal(rows: ChinaBalanceRow[]): { total: number | null; missing: string[] } {
  const missing = rows.filter(r => r.residual_mb == null).map(r => r.period)
  if (!rows.length || missing.length) return { total: null, missing }
  return { total: rows.reduce((sum, r) => sum + r.residual_mb!, 0), missing }
}

/** Latest row with a residual, and the latest row with any flow (which can be newer, awaiting an input). */
export function latest(rows: ChinaBalanceRow[]) {
  const complete = [...rows].reverse().find(r => r.residual != null) ?? null
  const flows = [...rows].reverse().find(r => r.imports != null || r.throughput != null || r.production != null) ?? null
  return { complete, flows: flows && flows !== complete ? flows : null }
}

export type ChartRow = {
  period: string; label: string; combined: boolean
  imports: number | null; production: number | null; throughput: number | null; exports: number | null
  residual: number | null; cumulative: number | null; restarted: boolean
}

export function chartRows(rows: ChinaBalanceRow[]): ChartRow[] {
  const sums = cumulative(rows)
  return rows.map((r, i) => ({
    period: r.period, label: periodLabel(r), combined: r.kind === 'jan_feb_combined',
    imports: r.imports, production: r.production, throughput: r.throughput, exports: r.exports,
    residual: r.residual, cumulative: sums[i].cumulative, restarted: sums[i].restarted
  }))
}

const FLOW_NAMES = { imports: 'imports', production: 'production', throughput: 'refinery processing', exports: 'exports' } as const

/** 'imports (2026-02 not stored), exports (not stored)' for a gap row. */
export function missingText(missing: ChinaBalanceRow['missing']) {
  return Object.entries(missing).map(([flow, reason]) => `${FLOW_NAMES[flow as keyof typeof FLOW_NAMES] ?? flow} (${reason})`).join(', ')
}
