import type { EuBreakdownChange, EuBreakdownComponent, EuBreakdownReading, EuCrudeBreakdown } from '../../shared/types/inventoryIntel.ts'
import { euRows, formatMb, formatPct } from './euCrude.ts'
import { BIG_FOUR_COLORS } from './usInventoryDetail.ts'
import { monthLabel } from '../../shared/lib/format.ts'

// Presentation helpers for the EU-27 commercial vs emergency crude section on /inventories. Every aggregate, change,
// reconciliation and reading comes from /api/inventory-intel/eu_crude_breakdown (inventory_intel/eu_crude_breakdown.py).

/** Component colours in the change chart (validated palette shared with the Big Four charts); the total is neutral. */
export const COMPONENT_COLORS = { commercial: BIG_FOUR_COLORS[1], emergency: BIG_FOUR_COLORS[2] } as const

export type BreakdownStat = { label: string; value: string; detail?: string }

const dateOnly = (iso: string | null | undefined) => iso ? iso.slice(0, 10) : null

/** Level, monthly change, year-to-date change, distance from the seasonal average, latest observation and source for
 * one component. A value the API could not compute shows "—" with its reason. */
export function componentStats(data: EuCrudeBreakdown, c: EuBreakdownComponent): BreakdownStat[] {
  const l = c.latest
  if (!c.available || !l) return []
  const win = c.windows?.[String(data.window)]
  const w = win?.available ? win.latest : undefined
  const ref = win?.reference_years ?? []
  const pending = c.pending?.[0]
  return [
    { label: 'Level', value: `${formatMb(l.value)} mb`, detail: `${Math.round(l.value_kt).toLocaleString('en-US')} kt` },
    { label: 'Month on month', value: l.change == null ? '—' : `${formatMb(l.change, true)} mb`,
      detail: l.change == null ? l.change_reason ?? undefined : `vs ${monthLabel(l.previous_period)}` },
    { label: 'Year to date', value: l.ytd_change == null ? '—' : `${formatMb(l.ytd_change, true)} mb`,
      detail: l.ytd_change == null ? l.ytd_reason ?? undefined : `since end ${monthLabel(l.ytd_period)}` },
    { label: `vs ${data.window}-yr avg`, value: w ? `${formatMb(w.deviation, true)} mb` : '—',
      detail: w ? `${formatPct(w.deviation_pct)} · ${w.range_position} ${ref[0]}–${ref.at(-1)} range` : win?.reason },
    { label: 'Latest', value: monthLabel(l.period),
      detail: c.stale ? `stale: ${c.age_months} months old` : pending ? `${monthLabel(pending.period)}: ${pending.reported}/27 reported` : 'all 27 members' },
    {
      label: 'Source',
      value: 'Eurostat',
      detail: [
        c.stk_flow,
        c.questionnaire,
        dateOnly(data.dataset_updated_at) ? `updated ${dateOnly(data.dataset_updated_at)}` : null
      ].filter(Boolean).join(' · ')
    }
  ]
}

/** Seasonal rows for a component's small chart: current and previous year against the configured window. */
export function seasonalRows(data: EuCrudeBreakdown, c: EuBreakdownComponent) {
  const year = Number(c.latest?.period.slice(0, 4))
  const years = [year - 1, year].filter(y => c.years?.includes(y))
  return { year, years, rows: euRows(c, c.windows?.[String(data.window)], years) }
}

/** Change chart rows: one per aligned month (all three components complete in the month and the month before). */
export function changeRows(changes: EuBreakdownChange[]) {
  return changes.map(c => ({ ...c, label: monthLabel(c.period).replace(/ (\d\d)(\d\d)$/, ' ’$2') }))
}

/** The readings to show; a withheld one keeps its reason. Monthly first, then year to date. */
export function readings(data: EuCrudeBreakdown): EuBreakdownReading[] {
  const order = { monthly: 0, ytd: 1 }
  return [...data.interpretations].sort((a, b) => order[a.kind] - order[b.kind])
}

export const readingTitle = (r: EuBreakdownReading) => r.kind === 'monthly' ? 'Latest month' : 'Year to date'
