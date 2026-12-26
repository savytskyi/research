// Presentation helpers for the WTI seasonality page. No statistics are computed here: every return, mean, median and
// percentile comes from pricing/seasonality.py; these functions only color, format, sort and arrange it for charts.
import type { MonthCell, Seasonality, SeasonalWindow, WindowKey, YearRow } from '../types/seasonality'

export const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
export const WINDOW_KEYS: WindowKey[] = ['5Y', '10Y', '15Y', '30Y', 'ALL']

// Heatmap scale (documented on the page): linear in |return|, saturating at MONTH_CAP for months and YEAR_CAP for the
// annual column, with a neutral band of ±NEUTRAL_BAND percentage points. Green = positive, red = negative.
export const MONTH_CAP = 15
export const YEAR_CAP = 50
export const NEUTRAL_BAND = 0.5
const POSITIVE_RGB = '55, 211, 154' // tailwind `positive` #37d39a
const NEGATIVE_RGB = '255, 107, 107' // tailwind `negative` #ff6b6b
const MIN_ALPHA = 0.1
const MAX_ALPHA = 0.75

/** Background for a return cell: transparent for null, slate for near zero, else green/red with alpha ∝ |value| / cap. */
export function heatColor(value: number | null | undefined, cap = MONTH_CAP): string {
  if (value == null || !Number.isFinite(value)) return 'transparent'
  if (Math.abs(value) < NEUTRAL_BAND) return 'rgba(139, 152, 168, 0.12)'
  const share = Math.min(Math.abs(value) / cap, 1)
  const alpha = MIN_ALPHA + (MAX_ALPHA - MIN_ALPHA) * share
  return `rgba(${value > 0 ? POSITIVE_RGB : NEGATIVE_RGB}, ${alpha.toFixed(3)})`
}

export function pct(value: number | null | undefined, digits = 1, sign = true): string {
  if (value == null || !Number.isFinite(value)) return '—'
  const text = value.toFixed(digits)
  return `${sign && value > 0 ? '+' : ''}${text === '-0.0' ? '0.0' : text}%`
}

export const share = (value: number | null | undefined) => value == null ? '—' : `${Math.round(value)}%`

export function money(value: number | null | undefined): string {
  if (value == null) return '—'
  return `${value < 0 ? '−' : ''}$${Math.abs(value).toFixed(2)}`
}

export type SortKey = 'year' | number | 'annual' // number = month index 0..11
export type SortState = { key: SortKey; desc: boolean }

/** Rows sorted by year or by a month/annual value; rows without a value always sink to the bottom. */
export function sortRows(rows: YearRow[], sort: SortState): YearRow[] {
  const valueOf = (row: YearRow): number | null => sort.key === 'year' ? row.year
    : sort.key === 'annual' ? (row.annual.status === 'missing' ? null : row.annual.value)
    : (row.months[sort.key]?.status === 'missing' ? null : row.months[sort.key]?.value ?? null)
  return [...rows].sort((a, b) => {
    const x = valueOf(a), y = valueOf(b)
    if (x == null && y == null) return b.year - a.year
    if (x == null) return 1
    if (y == null) return -1
    return sort.desc ? y - x || b.year - a.year : x - y || b.year - a.year
  })
}

/** Rows of the table for a window: the current year plus the window's historical years (newest first). */
export function windowRows(data: Seasonality, window: SeasonalWindow): YearRow[] {
  return data.rows.filter(row => row.year === data.current_year || (window.first != null && window.last != null && row.year >= window.first && row.year <= window.last))
}

export type ChartPoint = Record<string, number | string | null | [number, number]> & { slot: string }

/** One object per calendar slot (01-01 … 12-31) for the shared chart engine: avg_<KEY>, band ([p25, p75] of ``bandKey``), current,
 * y<YEAR> for the selected individual years, and ex_<KEY> for the comparison averages. */
export function chartPoints(data: Seasonality, opts: {
  averages: WindowKey[];
  bandKey: WindowKey | null;
  years: number[];
  comparison?: Array<{
    key: WindowKey;
    mean: number[] | null
  }>
}): ChartPoint[] {
  const windows = new Map(data.windows.map(w => [w.key, w]))
  const current = data.rows.find(r => r.year === data.current_year)?.path ?? null
  const yearPaths = opts.years.map(y => [y, data.rows.find(r => r.year === y)?.path ?? null] as const)
  const band = opts.bandKey ? windows.get(opts.bandKey)?.path : null
  return data.slots.map((slot, i) => {
    const point: ChartPoint = { slot }
    for (const key of opts.averages) point[`avg_${key}`] = windows.get(key)?.path?.mean?.[i] ?? null
    if (band?.p25 && band.p75) point.band = [band.p25[i], band.p75[i]]
    point.current = current?.[i] ?? null
    for (const [y, path] of yearPaths) point[`y${y}`] = path?.[i] ?? null
    for (const c of opts.comparison ?? []) point[`ex_${c.key}`] = c.mean?.[i] ?? null
    return point
  })
}

/** "11-12" -> "Nov 12". */
export function slotLabel(slot: string): string {
  const [m, d] = slot.split('-').map(Number)
  return `${MONTHS[m - 1]} ${d}`
}

/** First day of every month, for x-axis ticks. */
export const monthTicks = (slots: string[]) => slots.filter(s => s.endsWith('-01'))

/** Plain-language one-liner for a cell's tooltip header. */
export function cellTitle(cell: MonthCell): string {
  const label = `${MONTHS[cell.month - 1]} ${cell.year}`
  if (cell.status === 'missing') return `${label}: no value`
  return `${label}: ${pct(cell.value, 2)}${cell.status === 'provisional' ? ' (provisional)' : ''}`
}

/** Window label with its actual years, e.g. "10Y · 2016–2025". */
export function windowLabel(w: SeasonalWindow): string {
  const name = w.key === 'ALL' ? 'All' : w.key
  return w.first != null ? `${name} · ${w.first}–${w.last}` : name
}

/** Seasonal-average label with the requested window and the years actually averaged, e.g. "5Y (4 years)". */
export function pathLabel(w: SeasonalWindow, n: number | null | undefined = w.path?.n): string {
  const name = w.key === 'ALL' ? 'All' : w.key
  return n == null ? name : `${name} (${n} year${n === 1 ? '' : 's'})`
}

/** Why a seasonal average has fewer years than its window, e.g. "5Y 2021–2025: 4 of 5 years; 2024 has an incomplete path". */
export function pathShortfall(w: SeasonalWindow): string | null {
  if (!w.available || !w.path || w.years == null || w.path.n >= w.years) return null
  const missing = w.path.excluded.map(e => e.year)
  return `${windowLabel(w)}: ${w.path.n} of ${w.years} years; ${missing.join(', ')} ${missing.length === 1 ? 'has' : 'have'} an incomplete path`
}
