import type { EuCrude, EuCrudeScope, EuCrudeWindow } from '../../shared/types/inventoryIntel.ts'
import { ordinal } from './inventoryIntel.ts'
import { BIG_FOUR_COLORS, CURRENT_COLOR, PREVIOUS_YEAR_COLOR, historicalShade } from './usInventoryDetail.ts'
import { monthLabel } from '../../shared/lib/format.ts'

// Presentation helpers for the EU-27 crude oil inventories chart on /inventories. Every aggregate and statistic comes from
// /api/inventory-intel/eu_crude (inventory_intel/eu_crude.py); this only reshapes it for the shared chart engine and the stats strip.

/** Current year green, previous year blue, the year before orange (dataviz validator, dark surface #10161f); older
 * years on the muted ramp so they recede. */
export const TWO_YEARS_AGO_COLOR = BIG_FOUR_COLORS[1]

export type EuRow = { month: number; label: string; average: number | null; range: [number, number] | null; n: number
  missingYears: number[] } & Record<string, unknown>

/** The current (latest complete month's) year. */
export const currentYear = (scope: EuCrudeScope) => Number(scope.latest?.period.slice(0, 4))

/** By default the current year, the previous year and the year before, when stored. */
export function defaultYears(scope: EuCrudeScope): number[] {
  const year = currentYear(scope)
  const have = new Set(scope.years ?? [])
  return [year - 2, year - 1, year].filter(y => have.has(y))
}

/** One row per month of year; each drawn year is a key (`y2026`). A month a year lacks stays null, so the line breaks. */
export function euRows(scope: EuCrudeScope, window: EuCrudeWindow | undefined, years: number[]): EuRow[] {
  return (scope.rows ?? []).map(r => {
    const w = window?.rows[r.month - 1]
    const out: EuRow = { month: r.month, label: r.label, average: w?.average ?? null,
      range: w?.min == null || w?.max == null ? null : [w.min, w.max], n: w?.n ?? 0, missingYears: w?.missing_years ?? [] }
    for (const y of years) out[`y${y}`] = r.values[String(y)] ?? null
    return out
  })
}

export function yearColor(year: number, current: number, oldest: number) {
  if (year === current) return CURRENT_COLOR
  if (year === current - 1) return PREVIOUS_YEAR_COLOR
  if (year === current - 2) return TWO_YEARS_AGO_COLOR
  return historicalShade(year, oldest, current - 3)
}

/** Stroke per year: the current year thickest; the two years before solid; older years thin and faint. */
export function yearStroke(year: number, current: number, oldest: number) {
  const color = yearColor(year, current, oldest)
  if (year === current) return { color, width: 2.5, opacity: 1 }
  if (year >= current - 2) return { color, width: 1.75, opacity: 0.95, dash: year === current - 2 ? '5 3' : undefined }
  return { color, width: 1, opacity: 0.7 }
}

export type WindowOption = { window: number; available: boolean; title: string }
export function windowOptions(data: EuCrude, scope: EuCrudeScope): WindowOption[] {
  return data.windows.map(w => {
    const win = scope.windows?.[String(w)]
    const ref = win?.reference_years ?? []
    return { window: w, available: !!win?.available,
      title: win?.available ? `Average and range over ${ref[0]}–${ref.at(-1)} (at least ${win.required_years} of ${w} years per month)`
        : win?.reason ?? 'Not available' }
  })
}

/** The requested window when available, else the first available one (5 years normally). */
export function pickWindow(data: EuCrude, scope: EuCrudeScope, wanted: number) {
  const options = windowOptions(data, scope)
  return options.find(o => o.window === wanted && o.available)?.window ?? options.find(o => o.available)?.window ?? null
}

const sign = (x: number) => x < 0 ? '−' : x > 0 ? '+' : ''
export const formatMb = (v: number | null | undefined, signed = false, digits = 1) => v == null || !Number.isFinite(v) ? '—'
  : `${signed ? sign(v) : v < 0 ? '−' : ''}${Math.abs(v).toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })}`
export const formatPct = (v: number | null | undefined) => v == null || !Number.isFinite(v) ? '' : `${sign(v)}${Math.abs(v).toFixed(1)}%`
const dateOnly = (iso: string | null | undefined) => iso ? iso.slice(0, 10) : null

export type EuStat = { label: string; value: string; detail?: string }

/** Latest level, monthly change, distance from the window average (mb and %), seasonal percentile, latest observation,
 * source and freshness. Values come from the API; a missing one shows "—" with the reason. */
export function euStats(data: EuCrude, scope: EuCrudeScope, window: EuCrudeWindow | undefined): EuStat[] {
  const l = scope.latest
  if (!l) return []
  const w = window?.available ? window.latest : undefined
  const ref = window?.reference_years ?? []
  const span = ref.length ? `${ref[0]}–${ref.at(-1)}` : ''
  const pending = scope.pending?.[0]
  return [
    { label: 'Latest level', value: `${formatMb(l.value)} mb`, detail: `${monthLabel(l.period)} · ${Math.round(l.value_kt).toLocaleString('en-US')} kt` },
    {
      label: 'Monthly change',
      value: l.change == null ? '—' : `${formatMb(l.change, true)} mb`,
      detail: l.change == null ? l.change_reason ?? undefined : `vs ${monthLabel(l.previous_period)}${l.year_change != null ? ` · y/y ${formatMb(
        l.year_change,
        true
      )} mb` : ''}`
    },
    {
      label: `vs ${window?.window ?? ''}-yr avg`,
      value: w ? `${formatMb(w.deviation, true)} mb` : '—',
      detail: w ? `${formatPct(w.deviation_pct)} · avg ${formatMb(w.average)} mb (${span}${w.missing_years.length ? `, no ${w.missing_years.join(', ')}` : ''})` : window?.reason
    },
    {
      label: 'Seasonal percentile',
      value: w ? ordinal(w.percentile) : '—',
      detail: w ? (w.percentile == null ? w.percentile_reason ?? undefined : `${w.percentile_n} obs: same month ±1, ${span} · ${w.range_position} ${window?.window}-yr range`) : undefined
    },
    {
      label: 'Latest observation',
      value: monthLabel(l.period),
      detail: pending ? `${monthLabel(pending.period)}: ${pending.reported} of 27 reported (missing ${pending.missing_names.slice(
        0,
        3
      ).join(', ')}${pending.missing.length > 3 ? ` +${pending.missing.length - 3}` : ''})`
        : 'all 27 members reported'
    },
    { label: 'Source', value: `Eurostat ${data.dataset}`,
      detail: [data.dataset_updated_at ? `dataset updated ${dateOnly(data.dataset_updated_at)}` : null,
        data.retrieved_at ? `collected ${dateOnly(data.retrieved_at)}` : null].filter(Boolean).join(' · ') || undefined }
  ]
}

/** Gap months inside the history (some member missing), grouped by year for the method note: "2020 (12 months)". */
export function gapSummary(scope: EuCrudeScope): string[] {
  const byYear = new Map<string, Set<string>>()
  for (const g of scope.gaps ?? []) {
    const y = g.period.slice(0, 4)
    if (!byYear.has(y)) byYear.set(y, new Set())
    g.missing.forEach(m => byYear.get(y)!.add(m))
  }
  return [...byYear].map(([y, missing]) => {
    const n = (scope.gaps ?? []).filter(g => g.period.startsWith(y)).length
    return `${y}: ${n === 1 ? monthLabel(scope.gaps!.find(g => g.period.startsWith(y))!.period) : `${n} months`} (missing ${[...missing].join(', ')})`
  })
}

/** A month with a value whose neighbouring months are both missing (for example January 2025, next to the incomplete
 * February): a line draws nothing there, so it gets a dot instead. */
export function isolated(rows: Array<Record<string, unknown>>, key: string, index: number) {
  const has = (i: number) => typeof rows[i]?.[key] === 'number'
  return has(index) && !has(index - 1) && !has(index + 1)
}
