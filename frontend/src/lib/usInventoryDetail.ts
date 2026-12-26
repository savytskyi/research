import type { UsDetailChart } from '../../shared/types/inventoryIntel.ts'
import { formatDate } from '../../shared/lib/format.ts'
import { ordinal } from './inventoryIntel.ts'

// Presentation helpers for the US petroleum inventory detail charts on Market Pulse. Every aggregate, alignment and
// statistic comes from /api/inventory-intel/us_detail (inventory_intel/us_detail.py); this only reshapes it for the shared chart engine.

/** Current year dark green; the four prior Big Four years by offset (validated categorical, dark surface #10161f). */
export const CURRENT_COLOR = '#2ea043'
export const BIG_FOUR_COLORS = ['#5b8def', '#c9792a', '#a371f7', '#c75a7a', '#56b4c9'] as const
export const AVERAGE_COLOR = '#cbd5e1'
/** Total petroleum: the previous year stands out from the older years so the year-on-year gap is readable. */
export const PREVIOUS_YEAR_COLOR = BIG_FOUR_COLORS[0]
/** Week-of-year axes (Big Four, total petroleum); the seasonal and middle distillate charts use a month-of-year axis. */
export const weekAxis = (chart: UsDetailChart) => chart.group === 'big_four' || chart.group === 'total_petroleum'
/** Groups drawn with the five-year range band, the previous year highlighted and a latest-week summary (regional product
 * panels carry theirs in the comparison table). */
export const withRange = (chart: UsDetailChart) => chart.group === 'total_petroleum' || chart.group === 'middle_distillates' || chart.group === 'regional'
/** Middle distillate charts in display order: jet fuel, distillate, then their sum. */
export const MIDDLE_DISTILLATE_IDS = ['jet', 'distillate', 'distillate_jet'] as const
/** Big Four reads in thousand barrels; every other chart in million barrels. */
/** Thousand-tonne panels (regional kt series) stay in kt: tonnes are never shown as barrels. */
export const chartScale = (chart: UsDetailChart) => chart.group === 'big_four' || chart.unit === 'kt' ? 1 : 1000
const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

export type DetailRow = { slot: string; week: number; label: string; edge: boolean; average: number | null
  /** [min, max] of the five-year reference week, scaled; null without all five years. */
  range: [number, number] | null; periods: Record<string, string> } & Record<string, unknown>

/** One row per aligned week ending; each year is a key (`y2026`). A week a year lacks stays null, so the line breaks. */
export function detailRows(chart: UsDetailChart, scale = 1): DetailRow[] {
  const years = chart.years ?? []
  return (chart.rows ?? []).map(row => {
    const out: DetailRow = { slot: row.slot, week: row.week, label: row.label, edge: row.edge, periods: row.periods,
      average: row.average == null ? null : row.average / scale,
      range: row.average_min == null || row.average_max == null ? null : [row.average_min / scale, row.average_max / scale] }
    for (const y of years) out[`y${y}`] = row.values[String(y)] == null ? null : row.values[String(y)] / scale
    return out
  })
}

/** The latest year's last observed row: where the latest-week marker sits. */
export function latestRow(rows: DetailRow[], year: number) {
  return rows.filter(r => r[`y${year}`] != null).at(-1) ?? null
}

/** Month-of-year ticks: the first regular week ending in each month (edge rows are never ticks). */
export function monthTicks(rows: DetailRow[]) {
  const ticks: string[] = []
  let month = -1
  for (const r of rows) {
    if (r.edge) continue
    const m = Number(r.slot.slice(5, 7)) - 1
    if (m !== month) {
      ticks.push(r.slot)
      month = m
    }
  }
  return ticks
}

export const monthName = (slot: string) => MONTHS[Number(slot.slice(5, 7)) - 1] ?? ''

/** Muted single-hue ramp for historical years on the month charts: older years recede into the dark surface. */
export function historicalShade(year: number, first: number, last: number) {
  const t = last > first ? (year - first) / (last - first) : 1
  const from = [0x3a, 0x46, 0x56], to = [0x9f, 0xb3, 0xc8]
  return `#${from.map((c, i) => Math.round(c + (to[i] - c) * t).toString(16).padStart(2, '0')).join('')}`
}

/** Colour by year among the drawn years (`shown`, default every year in the payload): the current year green; up to five
 * Big Four prior years by offset; with more, or on the other groups, older years on the muted ramp, the ranged groups'
 * previous year blue. The ramp spans only the drawn years, so the oldest drawn line is always the darkest. */
export function yearColor(chart: UsDetailChart, year: number, shown?: number[]) {
  const years = shown ?? chart.years ?? []
  const current = chart.years?.at(-1) ?? years.at(-1)!
  const prior = years.filter(y => y !== current)
  if (year === current) return CURRENT_COLOR
  if (chart.group === 'big_four' && prior.length <= BIG_FOUR_COLORS.length) return BIG_FOUR_COLORS[(current - year - 1) % BIG_FOUR_COLORS.length]
  const first = prior[0] ?? year
  if (withRange(chart)) return year === current - 1 ? PREVIOUS_YEAR_COLOR : historicalShade(year, first, current - 2)
  return historicalShade(year, first, current - 1)
}

// ------------------------------------------------------------------------------------------------ history overlays
// Which historical years are drawn is a display choice. It never feeds the average, range, deviation or percentile:
// those come from the API over chart.reference.years (the five calendar years before the latest week), whatever is shown.

export type HistoryPreset = 'range' | 'last5' | 'last10' | 'all'
export const HISTORY_PRESETS: Array<{ id: HistoryPreset; label: string; title: string }> = [
  { id: 'range', label: '5-yr range', title: 'Current year, five-year average and min–max range only' },
  { id: 'last5', label: 'Last 5', title: 'Current year and each of the previous five calendar years' },
  { id: 'last10', label: 'Last 10', title: 'Current year and each of the previous ten calendar years' },
  { id: 'all', label: 'All', title: 'Current year and every stored year' }]
/** Compact by default: the current year against the five years behind the average. */
export const DEFAULT_HISTORY: HistoryPreset = 'last5'
export const isHistoryPreset = (v: unknown): v is HistoryPreset => HISTORY_PRESETS.some(p => p.id === v)

export type HistorySelection = {
  current: number
  /** Prior years drawn, oldest first; only years the chart has data for. */
  prior: number[]
  /** Calendar years inside the selected window with no stored observation: reported, never replaced by an older year. */
  missing: number[]
  /** Current year plus `prior`, oldest first. */
  shown: number[]
  /** Draw the reference min–max band. */
  band: boolean
}

/** The years drawn for a preset. Windows count calendar years back from the current year (last5 = current−5 … current−1),
 * so a year without data leaves a gap in the selection instead of pulling in an older year. */
export function historySelection(chart: UsDetailChart, preset: HistoryPreset): HistorySelection {
  const years = chart.years ?? []
  const current = years.at(-1)!
  const have = new Set(years)
  const span = preset === 'last5' ? 5 : preset === 'last10' ? 10 : preset === 'all' ? Math.max(0, current - (years[0] ?? current)) : 0
  const window = Array.from({ length: span }, (_, i) => current - span + i)
  const prior = window.filter(y => have.has(y))
  return { current, prior, missing: window.filter(y => !have.has(y)), shown: [...prior, current], band: preset === 'range' || withRange(chart) }
}

export type LineStyle = { color: string; width: number; opacity: number; dash?: string }
/** Above this many prior years, lines thin out and the legend collapses them into one ramp entry. */
export const MANY_YEARS = 6

/** Stroke for one year. The current year is always the thickest, fully opaque line; historical years get thinner and
 * fainter the more of them are drawn, so decades of lines read as a background distribution. */
export function lineStyle(chart: UsDetailChart, year: number, sel: HistorySelection): LineStyle {
  const bigFour = chart.group === 'big_four'
  if (year === sel.current) return { color: CURRENT_COLOR, width: bigFour ? 3 : 2.5, opacity: 1 }
  const color = yearColor(chart, year, sel.shown)
  const n = sel.prior.length
  if (bigFour && n <= BIG_FOUR_COLORS.length) return { color, width: 1.5, opacity: 0.9, dash: '5 3' }
  if (color === PREVIOUS_YEAR_COLOR && withRange(chart)) return { color, width: 1.5, opacity: 0.9 }
  return { color, width: n > 10 ? 0.75 : 1, opacity: n > 20 ? 0.5 : n > 10 ? 0.6 : 0.8 }
}

export type LegendEntry =
  | { kind: 'year'; year: number; style: LineStyle; current: boolean }
  | { kind: 'ramp'; from: number; to: number; count: number; colors: [string, string] }
  | { kind: 'average'; years: number[] }
  | { kind: 'range'; years: number[] }
  | { kind: 'missing'; years: number[] }
  /** No week has a reference average (history shorter than the window): say so instead of listing an absent line. */
  | { kind: 'no_reference'; years: number[] }

/** Legend that stays one or two lines: every year while there are few; beyond MANY_YEARS the current year, the
 * highlighted previous year and one ramp entry for the rest. Average and range name their fixed reference years. */
export function legendEntries(chart: UsDetailChart, sel: HistorySelection): LegendEntry[] {
  const year = (y: number): LegendEntry => ({ kind: 'year', year: y, style: lineStyle(chart, y, sel), current: y === sel.current })
  const out: LegendEntry[] = []
  if (sel.prior.length <= MANY_YEARS) out.push(...sel.prior.map(year))
  else {
    const highlighted = sel.prior.filter(y => lineStyle(chart, y, sel).color === PREVIOUS_YEAR_COLOR)
    const rest = sel.prior.filter(y => !highlighted.includes(y))
    out.push({ kind: 'ramp', from: rest[0], to: rest.at(-1)!, count: rest.length,
      colors: [lineStyle(chart, rest[0], sel).color, lineStyle(chart, rest.at(-1)!, sel).color] }, ...highlighted.map(year))
  }
  out.push(year(sel.current))
  const ref = chart.reference?.years ?? chart.average_years ?? []
  if (chart.rows && !chart.rows.some(r => r.average != null)) out.push({ kind: 'no_reference', years: ref })
  else {
    out.push({ kind: 'average', years: ref })
    if (sel.band) out.push({ kind: 'range', years: ref })
  }
  if (sel.missing.length) out.push({ kind: 'missing', years: sel.missing })
  return out
}

/** "2021–2025": the reference window as printed next to averages, ranges and percentiles. */
export function referenceLabel(chart: UsDetailChart) {
  const ref = chart.reference?.years ?? chart.average_years ?? []
  return ref.length ? `${ref[0]}–${ref.at(-1)}` : ''
}

const sign = (x: number) => x < 0 ? '−' : x > 0 ? '+' : ''
/** Thousand barrels with grouping (Big Four axis unit). */
export const formatKb = (kb: number | null | undefined, signed = false) => kb == null || !Number.isFinite(kb) ? '—'
  : `${signed ? sign(kb) : kb < 0 ? '−' : ''}${Math.abs(kb).toLocaleString('en-US', { maximumFractionDigits: 0 })}`
/** Thousand barrels shown in million barrels. */
export const formatMbFromKb = (kb: number | null | undefined, signed = false, digits = 1) => kb == null || !Number.isFinite(kb) ? '—'
  : `${signed ? sign(kb) : kb < 0 ? '−' : ''}${(Math.abs(kb) / 1000).toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })}`

/** A StatsStrip cell (components/StatsStrip.tsx); kept structural so this module stays free of React. */
export type TotalStat = { label: string; value: string; detail?: string }

const signedPct = (p: number | null | undefined) => p == null ? '' : `${p > 0 ? '+' : p < 0 ? '−' : ''}${Math.abs(p).toFixed(1)}%`

/** Total petroleum latest strip, in million barrels: level, week-on-week, year-on-year (aligned week a year earlier)
 * and the five-year same-season percentile. Every value comes from the API; missing ones show "—" with the reason. */
export function totalPetroleumStats(chart: UsDetailChart): TotalStat[] {
  const l = chart.latest
  if (!l) return []
  const mb = (v: number | null | undefined, signed = false) => v == null ? '—' : `${formatMbFromKb(v, signed)} mb`
  const avg = chart.average_years ?? []
  const span = avg.length ? `${avg[0]}–${avg.at(-1)}` : ''
  return [
    { label: 'Current', value: mb(l.value),
      detail: [`week ending ${l.period}`, l.released_at ? `released ${formatDate(l.released_at.slice(0, 10))}` : null].filter(Boolean).join(' · ') },
    { label: 'Weekly change', value: mb(l.change, true),
      detail: l.change == null ? 'No observation for the exact prior week' : l.previous_period ? `vs ${l.previous_period}` : undefined },
    { label: 'Year on year', value: mb(l.year_change, true),
      detail: l.year_change == null ? l.year_change_reason ?? 'No aligned week a year earlier'
        : `${signedPct(l.year_change_pct)} vs ${l.year_ago_period}` },
    { label: `5-yr percentile`, value: ordinal(l.percentile),
      detail: l.percentile == null ? l.percentile_reason ?? undefined
        : `same week ± 2 wks, ${span}${l.deviation != null ? ` · ${mb(l.deviation, true)} vs avg` : ''}` }
  ]
}

/** One row of the middle distillate comparison table (jet, distillate, distillate + jet), every value in million barrels
 * and taken from the API. `title` carries the reason a cell is "—". */
export type ComparisonCell = { value: string; title?: string }
export type ComparisonRow = { id: string; label: string; formula: string; level: ComparisonCell; change: ComparisonCell; yearChange: ComparisonCell
  deviation: ComparisonCell; range: ComparisonCell; percentile: ComparisonCell }

const COMPARISON_LABELS: Record<string, string> = { jet: 'Kerosene-type jet fuel', distillate: 'Distillate fuel oil', distillate_jet: 'Distillate + jet fuel' }

/** The five-year range at the latest week: the row the current year's latest observation is drawn in. */
export function latestRange(chart: UsDetailChart): [number, number] | null {
  const year = chart.years?.at(-1)
  const l = chart.latest
  if (!l || year == null) return null
  const row = chart.rows?.find(r => r.periods[String(year)] === l.period)
  return row?.average_min == null || row?.average_max == null ? null : [row.average_min, row.average_max]
}

export function comparisonRows(charts: UsDetailChart[]): ComparisonRow[] {
  const mb = (v: number | null | undefined, signed = false) => v == null ? '—' : formatMbFromKb(v, signed)
  return charts.filter(c => c.available && c.latest).map(c => {
    const l = c.latest!
    const range = latestRange(c)
    const avg = c.average_years ?? []
    const span = avg.length ? `${avg[0]}–${avg.at(-1)}` : 'five-year'
    return {
      id: c.id, label: COMPARISON_LABELS[c.id] ?? c.title, formula: c.formula,
      level: { value: mb(l.value), title: `week ending ${l.period}` },
      change: { value: mb(l.change, true), title: l.change == null ? 'No observation for the exact prior week' : `vs ${l.previous_period}` },
      yearChange: { value: l.year_change == null ? '—' : `${mb(l.year_change, true)}${l.year_change_pct == null ? '' : ` (${signedPct(l.year_change_pct)})`}`,
        title: l.year_change == null ? l.year_change_reason ?? 'No aligned week a year earlier' : `vs ${l.year_ago_period}` },
      deviation: { value: l.deviation == null ? '—' : `${mb(l.deviation, true)}${l.deviation_pct == null ? '' : ` (${signedPct(l.deviation_pct)})`}`,
        title: l.deviation == null ? l.average_reason ?? undefined : `${span} average ${mb(l.average)} mb` },
      range: { value: range ? `${mb(range[0])} – ${mb(range[1])}` : '—',
        title: range ? `min–max of the aligned week, ${span}` : 'Needs the aligned week in all five prior years' },
      percentile: { value: ordinal(l.percentile), title: l.percentile == null ? l.percentile_reason ?? undefined : `same week ± 2 wks, ${span}` }
    }
  })
}

/** Equal-scale axes: every chart gets a y-domain of the same width (so 1 mb is the same height in each), centred on its
 * own data and snapped to `step`. Values are in the charts' display unit (already scaled). */
export function equalSpanDomains(rowsById: Record<string, DetailRow[]>, step = 10, shownById: Record<string, number[]> = {}): Record<string, {
  domain: [number, number];
  ticks: number[]
}> {
  const extent: Record<string, [number, number]> = {}
  for (const [id, rows] of Object.entries(rowsById)) {
    // Only the drawn years: a hidden 1982 line must not widen today's axis.
    const shown = shownById[id] ? new Set(shownById[id].map(y => `y${y}`)) : null
    let lo = Infinity, hi = -Infinity
    for (const r of rows) {
      for (const [k, v] of Object.entries(r)) {
        if (((k.startsWith('y') && (!shown || shown.has(k))) || k === 'average') && typeof v === 'number') {
          lo = Math.min(lo, v)
          hi = Math.max(hi, v)
        }
      }
      if (r.range) {
        lo = Math.min(lo, r.range[0])
        hi = Math.max(hi, r.range[1])
      }
    }
    if (Number.isFinite(lo)) extent[id] = [lo, hi]
  }
  const spans = Object.values(extent).map(([lo, hi]) => hi - lo)
  if (!spans.length) return {}
  // One extra step absorbs the snapping of the lower bound, so the data always fits inside the shared width.
  const width = (Math.ceil(Math.max(...spans) / step) + 1) * step
  const tickStep = width / step > 8 ? step * Math.ceil(width / step / 6) : step
  const out: Record<string, { domain: [number, number]; ticks: number[] }> = {}
  for (const [id, [lo, hi]] of Object.entries(extent)) {
    // Stocks are never negative: an axis that would dip below zero is moved up to start at 0 (same width, data still inside).
    const low = Math.max(0, Math.floor(((lo + hi) / 2 - width / 2) / step) * step)
    const start = Math.ceil(low / tickStep) * tickStep
    const ticks: number[] = []
    for (let t = start; t <= low + width; t += tickStep) ticks.push(t)
    out[id] = { domain: [low, low + width], ticks }
  }
  return out
}

/** A StatsStrip cell for the Big Four latest strip (same shape as TotalStat). */
export type LatestStat = { label: string; value: string; detail?: string }

/** The latest observation, shown above each Big Four chart: level, weekly change, distance from the five-year
 * average and the same-season percentile against the previous five completed years. Values are the chart's kb. */
export function latestStats(chart: UsDetailChart): LatestStat[] {
  const l = chart.latest
  if (!l) return []
  const kb = (v: number | null, signed = false) => v == null ? '—' : `${formatKb(v, signed)} kb`
  const week = chart.rows?.find(r => !r.edge && Object.values(r.periods).includes(l.period))?.week
  const years = l.percentile_years ?? chart.average_years ?? []
  const span = years.length ? `${years[0]}–${years.at(-1)}` : ''
  let rank: string | undefined
  if (l.percentile == null) rank = l.percentile_reason ?? undefined
  else if (l.percentile_min != null && l.value < l.percentile_min) rank = `Below all ${l.percentile_n} same-season weeks: a ${years.length}-year low (prior low ${kb(l.percentile_min)})`
  else if (l.percentile_max != null && l.value > l.percentile_max) rank = `Above all ${l.percentile_n} same-season weeks: a ${years.length}-year high (prior high ${kb(l.percentile_max)})`
  else if (l.percentile_min != null && l.percentile_max != null) rank = `${l.percentile_n} same-season weeks, range ${kb(l.percentile_min)} – ${kb(l.percentile_max)}`
  return [
    { label: week ? `Latest · week ${week}` : 'Latest', value: kb(l.value),
      detail: [`week ending ${l.period}`, l.released_at ? `released ${formatDate(l.released_at.slice(0, 10))}` : null].filter(Boolean).join(' · ') },
    { label: 'Week on week', value: kb(l.change, true),
      detail: l.change == null ? 'No observation for the exact prior week' : l.previous_period ? `vs ${l.previous_period}` : undefined },
    {
      label: `vs ${chart.average_years?.length ?? 5}-yr avg ${chart.average_years?.[0] ?? ''}–${chart.average_years?.at(-1) ?? ''}`,
      value: kb(
        l.deviation,
        true
      ),
      detail: l.deviation == null ? l.average_reason ?? undefined
        : `${l.deviation_pct != null ? `${l.deviation_pct > 0 ? '+' : l.deviation_pct < 0 ? '−' : ''}${Math.abs(l.deviation_pct).toFixed(1)}% · ` : ''}average ${kb(l.average)}`
    },
    { label: `Percentile vs ${span}`, value: ordinal(l.percentile), detail: rank }
  ]
}
