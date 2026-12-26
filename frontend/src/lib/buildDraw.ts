import type { BuildDrawDataset, BuildDrawDescriptor, BuildDrawFrequency, BuildDrawIndex, BuildDrawSource, CellStatus, GeographyGroup, MonthRange } from '../types/buildDraw'

// Inventory build/draw seasonality: selector resolution and chart arrangement. The numbers come from
// /api/inventory-intel/build_draw (inventory_intel/build_draw.py); nothing here computes a statistic.

export type Metric = 'change' | 'level' | 'deviation'
export type SourceChoice = 'all' | BuildDrawSource
export type Selection = { frequency: BuildDrawFrequency; source: SourceChoice; geography: string; product: string; metric: Metric }
export type Option<T extends string = string> = { value: T; label: string; disabled?: boolean; title?: string }
export type GeographyOption = Option & { group: GeographyGroup | 'all' }

export const SOURCES: BuildDrawSource[] = ['EIA', 'Eurostat', 'JODI']
export const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']
export const MAX_MULTIPLES = 9
export const DEFAULT_SELECTION: Selection = { frequency: 'weekly', source: 'all', geography: 'us', product: 'crude', metric: 'change' }
const GROUP_ORDER: GeographyGroup[] = ['region', 'us_region', 'aggregate', 'country']

const inGeography = (d: BuildDrawDescriptor, geography: string) => geography === 'all' ? d.geography_group !== 'country' : d.geography === geography

/** Valid selection plus the options of every control; an invalid choice falls back to the first valid one. Only
 * combinations backed by a stored dataset are selectable, and "All" never adds sources together: it lists them. */
export function resolveSelection(index: BuildDrawIndex, wanted: Selection) {
  const all = index.datasets
  const frequencies: Array<Option<BuildDrawFrequency>> = (['weekly', 'monthly'] as const).map(f => {
    const n = all.filter(d => d.frequency === f).length
    return { value: f, label: f === 'weekly' ? 'Weekly' : 'Monthly', disabled: n === 0, title: n ? `${n} datasets` : 'No stored dataset' }
  })
  const frequency = frequencies.find(f => f.value === wanted.frequency && !f.disabled)?.value ?? frequencies.find(f => !f.disabled)?.value ?? 'weekly'
  const inFrequency = all.filter(d => d.frequency === frequency)
  const sources: Array<Option<SourceChoice>> = [{ value: 'all', label: 'All' }, ...SOURCES.map(s => {
    const n = inFrequency.filter(d => d.source === s).length
    return { value: s, label: s, disabled: n === 0, title: n ? undefined : `No ${frequency} ${s} dataset` }
  })]
  const source = sources.find(s => s.value === wanted.source && !s.disabled)?.value ?? 'all'
  const inSource = inFrequency.filter(d => source === 'all' || d.source === source)
  const seen = new Map<string, BuildDrawDescriptor>()
  for (const d of inSource) if (!seen.has(d.geography)) seen.set(d.geography, d)
  const geographies: GeographyOption[] = [
    {
      value: 'all',
      label: 'All available',
      group: 'all',
      title: 'Every region and aggregate as separate charts (pick a country to see one)'
    },
    ...[...seen.values()].sort((a, b) => GROUP_ORDER.indexOf(a.geography_group) - GROUP_ORDER.indexOf(b.geography_group)
      || (a.geography_group === 'country' ? a.geography_label.localeCompare(b.geography_label) : 0))
      .map(d => ({ value: d.geography, label: d.geography_label, group: d.geography_group }))
  ]
  const geography = geographies.some(g => g.value === wanted.geography) ? wanted.geography : 'all'
  const inGeo = inSource.filter(d => inGeography(d, geography))
  const products: Option[] = index.products.map(p => {
    const n = inGeo.filter(d => d.product === p.id).length
    return { value: p.id, label: p.label, disabled: n === 0, title: n ? p.definition : `Not available for this ${frequency} source/geography` }
  })
  const product = products.find(p => p.value === wanted.product && !p.disabled)?.value ?? products.find(p => !p.disabled)?.value ?? wanted.product
  const datasets = inGeo.filter(d => d.product === product)
  const metric = wanted.metric
  return { selection: { frequency, source, geography, product, metric }, frequencies, sources, geographies, products, datasets }
}

// ------------------------------------------------------------------------------------------------ chart points
export type Point = { slot: number; label: string } & Record<string, number | [number, number] | string | null | undefined>

export type ChartOptions = { metric: Metric; averages: string[]; band: string | null; years: number[]; window: string }

/** One row per calendar slot. Missing values stay null (lines break, bars are absent): never zero. */
export function chartPoints(ds: BuildDrawDataset, opts: ChartOptions): Point[] {
  const key = opts.metric === 'level' ? 'level' : 'change'
  const byYear = new Map(ds.years.map(y => [y.year, y]))
  const current = byYear.get(ds.current_year)
  const windows = new Map(ds.windows.map(w => [w.key, w]))
  const points: Point[] = []
  for (let i = 0; i < ds.slots; i++) {
    const p: Point = { slot: i + 1, label: ds.slot_dates[i] }
    if (opts.metric === 'deviation') {
      const w = windows.get(opts.window)
      p.deviation = w?.available ? w.deviation?.[i] ?? null : null
      p.ytd_deviation = w?.available ? w.ytd_deviation?.[i] ?? null : null
    } else {
      p.current = current?.[key][i] ?? null
      for (const y of opts.years) if (y !== ds.current_year) p[`y${y}`] = byYear.get(y)?.[key][i] ?? null
      for (const k of opts.averages) {
        const w = windows.get(k)
        p[`avg_${k}`] = w?.available ? w[key]?.mean[i] ?? null : null
      }
      const b = opts.band ? windows.get(opts.band) : undefined
      const lo = b?.available ? b[key]?.lo[i] : null
      const hi = b?.available ? b[key]?.hi[i] : null
      p.band = lo != null && hi != null ? [lo, hi] : null
    }
    points.push(p)
  }
  // Week 53 is drawn only when something has a value there.
  const last = points.at(-1)
  if (ds.frequency === 'weekly' && last && Object.entries(last).every(([k, v]) => k === 'slot' || k === 'label' || v == null)) points.pop()
  return points
}

/** Weekly axis ticks: the first slot whose 7-day span starts in each month (slot_dates are "Mon D"). */
export function slotTicks(ds: BuildDrawDataset): number[] {
  if (ds.frequency === 'monthly') return Array.from({ length: 12 }, (_, i) => i + 1)
  const ticks: number[] = []
  let month = ''
  ds.slot_dates.forEach((label, i) => {
    const m = label.slice(0, 3)
    if (m !== month && i < 52) {
      ticks.push(i + 1)
      month = m
    }
  })
  return ticks
}

export function tickLabel(ds: BuildDrawDataset, slot: number) {
  return ds.frequency === 'monthly' ? MONTHS[slot - 1] : ds.slot_dates[slot - 1].slice(0, 3)
}

/** "Week 45 · ends Nov 5–11": the n-th week ending of a year falls on one of these 7 days (non-leap calendar). */
export function slotTitle(ds: Pick<BuildDrawDataset, 'frequency'>, slot: number) {
  if (ds.frequency === 'monthly') return MONTHS[slot - 1]
  const day = (offset: number) => {
    const d = new Date(Date.UTC(2001, 0, 1 + offset))
    return `${MONTHS[d.getUTCMonth()]} ${d.getUTCDate()}`
  }
  const from = day((slot - 1) * 7)
  const to = slot === 53 ? 'Dec 31' : day((slot - 1) * 7 + 6)
  return `Week ${slot} · ends ${from === to ? from : `${from}–${to.startsWith(from.slice(0, 3)) ? to.slice(4) : to}`}`
}

// ------------------------------------------------------------------------------------------------ formatting
export function amount(value: number | null | undefined, unit: string, signed = true) {
  if (value == null || !Number.isFinite(value)) return '—'
  const digits = unit === 'kt' ? 0 : Math.abs(value) >= 100 ? 1 : 2
  const text = Math.abs(value).toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })
  const zero = Number(text.replace(/,/g, '')) === 0
  const sign = zero ? '' : value < 0 ? '−' : signed ? '+' : ''
  return `${sign}${text} ${unit}`
}

export function buildWord(value: number | null | undefined) {
  if (value == null) return 'no change reported'
  return value > 0 ? 'build' : value < 0 ? 'draw' : 'unchanged'
}

export function percentileText(p: number | null | undefined) {
  if (p == null) return '—'
  const r = Math.round(p)
  const suffix = r % 100 >= 11 && r % 100 <= 13 ? 'th' : ['th', 'st', 'nd', 'rd'][r % 10] ?? 'th'
  return `${r}${suffix}`
}

export function rangeLabel(r: MonthRange) {
  return r.start === r.end ? MONTHS[r.start - 1] : `${MONTHS[r.start - 1]}–${MONTHS[r.end - 1]}`
}

export function periodLabel(ds: Pick<BuildDrawDataset, 'frequency' | 'latest'>) {
  const d = ds.latest.period
  return ds.frequency === 'weekly' ? `week ending ${d} (week ${ds.latest.slot})` : `${MONTHS[Number(d.slice(5, 7)) - 1]} ${d.slice(0, 4)}`
}

/** The completed years shown by a preset, newest first (never the current year, which is always drawn). */
export function presetYears(ds: BuildDrawDataset, count: number) {
  return ds.years.map(y => y.year).filter(y => y < ds.current_year).slice(-count)
}

// ------------------------------------------------------------------------------------------------ heat table
export type TableView = 'weekly' | 'monthly'
export type TableCell = { value: number | null; status: CellStatus; weeks?: number | null }
export type TableRow = { year: number; cells: TableCell[]; total: TableCell }
export type TableSort = { key: 'year' | 'total' | number; desc: boolean }

/** Year rows for the heat table. Weekly cells are the weekly changes (blank where a week has no change); monthly
 * cells and the year total come from the API's month-end rows. rows: a window key (current year + that window's
 * years) or 'all'. Newest first. */
export function tableRows(ds: BuildDrawDataset, view: TableView, rows: string): TableRow[] {
  const months = new Map(ds.table.months.map(r => [r.year, r]))
  const w = ds.windows.find(x => x.key === rows)
  const keep = (y: number) => rows === 'all' || y === ds.current_year || (w != null && y >= w.first && y <= w.last)
  const out: TableRow[] = []
  for (const y of [...ds.years].reverse()) {
    if (!keep(y.year)) continue
    const m = months.get(y.year)
    const total: TableCell = { value: m?.total ?? null, status: m?.total_status ?? null }
    const cells: TableCell[] = view === 'weekly'
      ? y.change.map(v => ({ value: v, status: v == null ? null : 'complete' }))
      : Array.from({ length: 12 }, (_, i) => ({ value: m?.values[i] ?? null, status: m?.status[i] ?? null, weeks: m?.weeks[i] ?? null }))
    out.push({ year: y.year, cells, total })
  }
  return out
}

/** Columns to show: weeks 1-52, plus 53 only when some row has a value there; months 1-12. */
export function tableColumns(view: TableView, rows: TableRow[]) {
  if (view === 'monthly') return Array.from({ length: 12 }, (_, i) => i)
  const n = rows.some(r => r.cells[52]?.value != null) ? 53 : 52
  return Array.from({ length: n }, (_, i) => i)
}

export function sortTableRows(rows: TableRow[], sort: TableSort, currentYear: number): TableRow[] {
  const value = (r: TableRow) => sort.key === 'year' ? r.year : sort.key === 'total' ? r.total.value : r.cells[sort.key]?.value ?? null
  const current = rows.filter(r => r.year === currentYear)
  const rest = rows.filter(r => r.year !== currentYear).sort((a, b) => {
    const x = value(a), y = value(b)
    if (x == null && y == null) return b.year - a.year
    if (x == null) return 1
    if (y == null) return -1
    return sort.desc ? y - x : x - y
  })
  return [...current, ...rest]
}

/** Colour scale cap: the 90th percentile of |value| among complete cells, so one outlier does not wash out the rest. */
export function heatCap(values: Array<number | null | undefined>) {
  const xs = values.filter((v): v is number => v != null && Number.isFinite(v)).map(Math.abs).sort((a, b) => a - b)
  if (!xs.length) return 1
  return xs[Math.min(xs.length - 1, Math.floor(0.9 * (xs.length - 1)))] || xs.at(-1) || 1
}

/** Green for builds, red for draws, alpha ∝ |value| / cap; near zero (< 5 % of the cap) is neutral gray. */
export function buildDrawColor(value: number | null | undefined, cap: number) {
  if (value == null || !Number.isFinite(value)) return 'transparent'
  if (Math.abs(value) < cap * 0.05) return 'rgba(139, 152, 168, 0.12)'
  const alpha = 0.1 + 0.65 * Math.min(Math.abs(value) / cap, 1)
  return `rgba(${value > 0 ? '55, 211, 154' : '255, 107, 107'}, ${alpha.toFixed(3)})`
}

/** Compact cell text: "+4.7" (mb) or "+1,234" (kt); "—" when missing. */
export function cellText(value: number | null | undefined, unit: string) {
  if (value == null || !Number.isFinite(value)) return '—'
  const digits = unit === 'kt' ? 0 : 1
  const text = Math.abs(value).toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })
  const zero = Number(text.replace(/,/g, '')) === 0
  return `${zero ? '' : value > 0 ? '+' : '−'}${text}`
}

/** Month header groups for the weekly table: [{label, span}] from the axis ticks. */
export function weekGroups(ds: BuildDrawDataset, columns: number) {
  const ticks = slotTicks(ds)
  return ticks.map((t, i) => ({ label: MONTHS[i], span: Math.min(ticks[i + 1] ?? columns + 1, columns + 1) - t })).filter(g => g.span > 0)
}
