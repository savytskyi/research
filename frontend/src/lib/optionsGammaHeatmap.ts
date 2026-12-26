// Multi-day gamma / OI heatmap (Options Flow -> Gamma -> panel 10): pure helpers over /api/options/gamma-snapshot-heatmap.
// The x axis gives every CME session the same width and places each snapshot at its actual capture time within
// the session; nothing is drawn where no snapshot exists. Color scales are global over the whole matrix, never per
// column, so a change in exposure over time stays visible.
import type { GammaSnapshotHeatmapColumn, GammaSnapshotHeatmapResponse, ScheduledSlot, SlotStatus } from '../../shared/types/optionsGamma'

type Num = number | null

export type HeatmapValue = 'gross' | 'signed' | 'call' | 'put' | 'oi' | 'oi_change' | 'gamma_change'
export type HeatmapScaleKind = 'sequential' | 'diverging'
export const HEATMAP_VALUES: { value: HeatmapValue; label: string; kind: HeatmapScaleKind; measure: 'gamma' | 'oi' }[] = [
  { value: 'gross', label: 'Gross gamma (calls + puts)', kind: 'sequential', measure: 'gamma' },
  { value: 'signed', label: 'Signed GEX proxy (calls − puts)', kind: 'diverging', measure: 'gamma' },
  { value: 'call', label: 'Call gamma', kind: 'sequential', measure: 'gamma' },
  { value: 'put', label: 'Put gamma', kind: 'sequential', measure: 'gamma' },
  { value: 'gamma_change', label: 'Δ Gross gamma vs previous snapshot', kind: 'diverging', measure: 'gamma' },
  { value: 'oi', label: 'Open interest (calls + puts)', kind: 'sequential', measure: 'oi' },
  { value: 'oi_change', label: 'OI change vs previous OI session', kind: 'diverging', measure: 'oi' }
]
export const HEATMAP_DAYS = [1, 5, 10, 20] as const
export const HEATMAP_RANGES = [10, 15, 20, 30] as const

export type HeatmapZone = 'America/New_York' | 'America/Chicago' | 'UTC' | 'local'
export const HEATMAP_ZONES: { value: HeatmapZone; label: string }[] = [
  { value: 'America/New_York', label: 'ET' }, { value: 'America/Chicago', label: 'CT' }, { value: 'UTC', label: 'UTC' },
  { value: 'local', label: 'Local' }
]
export const EXCHANGE_ZONE = 'America/New_York'

/** Cell state: `missing` = strike not observed in that snapshot (never 0); `no_new_oi` = the snapshot repeats the
 * previous snapshot's exchange OI session; `no_base` = no earlier OI session of the same future to compare with. */
export type HeatmapCell = { value: Num; state: 'ok' | 'missing' | 'no_new_oi' | 'no_base' }

const layer = (data: GammaSnapshotHeatmapResponse, name: keyof GammaSnapshotHeatmapResponse['layers'], s: number, c: number): Num =>
  data.layers[name]?.[s]?.[c] ?? null
const add = (a: Num, b: Num): Num => a == null ? b : b == null ? a : a + b

export function cellValue(data: GammaSnapshotHeatmapResponse, choice: HeatmapValue, s: number, c: number): HeatmapCell {
  const call = layer(data, 'call', s, c), put = layer(data, 'put', s, c)
  const callOi = layer(data, 'call_oi', s, c), putOi = layer(data, 'put_oi', s, c)
  const observed = callOi != null || putOi != null || call != null || put != null
  if (choice === 'oi_change') {
    const column = data.columns[c]
    const value = add(layer(data, 'call_oi_change', s, c), layer(data, 'put_oi_change', s, c))
    if (!column.oi_base) return { value: null, state: 'no_base' }
    if (!column.oi_new) return { value, state: 'no_new_oi' }
    return { value, state: value == null ? 'missing' : 'ok' }
  }
  const value = choice === 'gross' ? add(call, put)
    : choice === 'signed' ? (call == null && put == null ? null : (call ?? 0) - (put ?? 0))
    : choice === 'call' ? call : choice === 'put' ? put
    : choice === 'oi' ? add(callOi, putOi)
    : layer(data, 'gross_change', s, c)
  return { value, state: value == null ? 'missing' : observed || choice === 'gamma_change' ? 'ok' : 'missing' }
}

/** Global color scale bound: the 99th percentile of |value| over every observed cell of every column (one scale for
 * the whole matrix). Cells above it are drawn at full intensity; the legend says so. */
export function scaleBound(data: GammaSnapshotHeatmapResponse, choice: HeatmapValue): { bound: number; max: number; clipped: number } {
  const values: number[] = []
  for (let s = 0; s < data.strikes.length; s++) for (let c = 0; c < data.columns.length; c++) {
    const cell = cellValue(data, choice, s, c)
    if (cell.state === 'ok' && cell.value != null && cell.value !== 0) values.push(Math.abs(cell.value))
  }
  if (!values.length) return { bound: 0, max: 0, clipped: 0 }
  values.sort((a, b) => a - b)
  const bound = values[Math.min(values.length - 1, Math.floor(values.length * 0.99))]
  return { bound, max: values[values.length - 1], clipped: values.filter(v => v > bound).length }
}

// Palettes for the dark panel: magnitude raises lightness. Sequential = one hue; diverging = red (negative) and blue
// (positive) around a neutral gray.
const NEUTRAL: [number, number, number] = [43, 50, 60]
const SEQUENTIAL: [number, number, number][] = [[20, 32, 44], [22, 110, 140], [125, 211, 252]]
const BLUE: [number, number, number][] = [NEUTRAL, [47, 111, 214], [142, 197, 255]]
const RED: [number, number, number][] = [NEUTRAL, [214, 69, 69], [255, 163, 163]]
export const HEATMAP_COLORS = { negative: '#d64545', positive: '#2f6fd6', neutral: '#2b323c', sequential: '#16728c' }

function ramp(stops: [number, number, number][], t: number) {
  const x = Math.max(0, Math.min(1, t)) * (stops.length - 1)
  const i = Math.min(stops.length - 2, Math.floor(x)), f = x - i
  const [a, b] = [stops[i], stops[i + 1]]
  return `rgb(${a.map((v, k) => Math.round(v + (b[k] - v) * f)).join(',')})`
}

export function heatColor(value: Num, bound: number, kind: HeatmapScaleKind, mode: 'linear' | 'sqrt' = 'sqrt'): string | null {
  if (value == null) return null
  const raw = bound > 0 ? Math.min(1, Math.abs(value) / bound) : 0
  const t = mode === 'sqrt' ? Math.sqrt(raw) : raw
  if (kind === 'sequential') return ramp(SEQUENTIAL, t)
  return ramp(value < 0 ? RED : BLUE, t)
}

// Time ----------------------------------------------------------------------------------------
const formatters = new Map<string, Intl.DateTimeFormat>()
function parts(ms: number, zone: string) {
  const key = zone
  let f = formatters.get(key)
  if (!f) {
    f = new Intl.DateTimeFormat('en-US', {
      timeZone: zone,
      hourCycle: 'h23',
      year: 'numeric',
      month: '2-digit',
      day: '2-digit',
      hour: '2-digit',
      minute: '2-digit',
      weekday: 'short'
    })
    formatters.set(key, f)
  }
  return Object.fromEntries(f.formatToParts(ms).map(p => [p.type, p.value])) as Record<string, string>
}

/** Minutes after midnight of `iso` in `zone`. */
export function zoneMinutes(iso: string, zone = EXCHANGE_ZONE) {
  const p = parts(Date.parse(iso), zone)
  return Number(p.hour) * 60 + Number(p.minute)
}

export function zoneLabel(zone: HeatmapZone) {
  return zone === 'local' ? 'local' : HEATMAP_ZONES.find(z => z.value === zone)?.label ?? zone
}

/** "Thu 11-05 09:46 ET" in the chosen zone ('local' = the browser's). */
export function fmtHeatmapTime(iso: string | null | undefined, zone: HeatmapZone, withDay = true) {
  if (!iso) return '—'
  const tz = zone === 'local' ? Intl.DateTimeFormat().resolvedOptions().timeZone : zone
  const p = parts(Date.parse(iso), tz)
  return `${withDay ? `${p.weekday} ${p.month}-${p.day} ` : ''}${p.hour}:${p.minute} ${zoneLabel(zone)}`
}

export function fmtSession(date: string) {
  const day = new Date(`${date}T12:00:00Z`)
  return `${['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'][day.getUTCDay()]} ${date.slice(5)}`
}

// Axis ----------------------------------------------------------------------------------------
export type HeatmapAxis = {
  /** exchange-time minutes shown per session */
  span: [number, number]
  days: { date: string; closed: boolean; holiday: string | null; x0: number; x1: number; columns: number[] }[]
  /** one rectangle per snapshot, x in [0, 1] of the plot width */
  cells: { col: number; x0: number; x1: number }[]
  /** windows of the current schedule without a completed snapshot, each with its state */
  slots: AxisSlot[]
  /** the slots whose window closed with no attempt (subset of slots) */
  missed: AxisSlot[]
  /** x of a moment within its session, or null outside the shown sessions */
  x: (iso: string, date: string) => number | null
}

export type AxisSlot = { date: string; name: string; x: number; start: string; end: string; status: SlotStatus; slot: ScheduledSlot }

/** A slot's state now. The server classifies from run rows and the attempt log, but its response may be cached
 * while no data changes, so clock-driven transitions (upcoming -> open -> missed/failed) are applied here. A slot is
 * missed or failed only once its window has closed. `hit`: a snapshot column started inside the window (older API). */
export function slotState(slot: ScheduledSlot, now = Date.now(), hit = false): SlotStatus {
  if (slot.status === 'completed' || hit) return 'completed'
  if (slot.status === 'running' || slot.status === 'failed' || slot.status === 'missed') return slot.status
  if (now < Date.parse(slot.start)) return 'upcoming'
  if (now < Date.parse(slot.end)) return 'open'
  return slot.attempts?.length ? 'failed' : 'missed'
}

export const SLOT_LABEL: Record<SlotStatus, string> = {
  upcoming: 'upcoming', open: 'window open, pending', running: 'collection running', completed: 'completed',
  failed: 'attempted, no usable snapshot', missed: 'missed: window closed without an attempt'
}

const CLOSED_WEIGHT = 0.25
const DEFAULT_SPAN: [number, number] = [7 * 60 + 30, 14 * 60 + 30]

/** Sessions side by side (closed days narrow), exchange time within each; a snapshot spans from its first capture to
 * the next snapshot of that session or `intervalHours` later, whichever comes first, and never past the session. */
export function buildAxis(data: GammaSnapshotHeatmapResponse, intervalHours: number | null, now = Date.now()): HeatmapAxis {
  let [lo, hi] = DEFAULT_SPAN
  for (const c of data.columns) {
    lo = Math.min(lo, zoneMinutes(c.first_captured_at))
    hi = Math.max(hi, zoneMinutes(c.last_captured_at) + 10)
  }
  for (const s of data.sessions) for (const w of s.expected_windows) {
    lo = Math.min(lo, zoneMinutes(w.start))
    hi = Math.max(hi, zoneMinutes(w.end))
  }
  lo = Math.max(0, Math.floor(lo / 60) * 60)
  hi = Math.min(24 * 60, Math.ceil(hi / 60) * 60)
  const weights = data.sessions.map(s => s.session || s.columns.length ? 1 : CLOSED_WEIGHT)
  const total = weights.reduce((a, b) => a + b, 0) || 1
  let at = 0
  const days = data.sessions.map((s, i) => {
    const x0 = at / total
    at += weights[i]
    return { date: s.trading_date, closed: !s.session, holiday: s.holiday, x0, x1: at / total, columns: s.columns }
  })
  const byDate = new Map(days.map(d => [d.date, d]))
  const x = (iso: string, date: string) => {
    const day = byDate.get(date)
    if (!day) return null
    const m = Math.max(lo, Math.min(hi, zoneMinutes(iso)))
    return day.x0 + (m - lo) / (hi - lo) * (day.x1 - day.x0)
  }
  const step = (intervalHours ?? 3) * 60
  const cells = data.columns.map((column, col) => {
    const day = byDate.get(column.trading_date)!
    const start = zoneMinutes(column.first_captured_at)
    const next = day.columns.filter(i => i > col).map(i => zoneMinutes(data.columns[i].first_captured_at))
    const end = Math.min(start + step, next.length ? Math.min(...next) : hi, hi)
    const span = day.x1 - day.x0
    return { col, x0: day.x0 + (Math.max(lo, start) - lo) / (hi - lo) * span, x1: day.x0 + (Math.max(end, start + 1) - lo) / (hi - lo) * span }
  })
  const slots: AxisSlot[] = []
  for (const s of data.sessions) for (const w of s.expected_windows) {
    const hit = s.columns.some(i => {
      const started = Date.parse(data.columns[i].started_at)
      return started >= Date.parse(w.start) && started < Date.parse(w.end)
    })
    const status = slotState(w, now, hit)
    if (status !== 'completed') slots.push({ date: s.trading_date, name: w.name, x: x(w.start, s.trading_date)!, start: w.start, end: w.end, status, slot: w })
  }
  return { span: [lo, hi], days, cells, slots, missed: slots.filter(m => m.status === 'missed'), x }
}

/** Fractional row of `price` on a strike axis listed top-down (descending); null outside it. Between listed strikes
 * the position is linear, so uneven strike spacing does not bend the price line. */
export function priceRow(strikesDesc: number[], price: Num): Num {
  if (price == null || strikesDesc.length < 2) return null
  const top = strikesDesc[0], bottom = strikesDesc[strikesDesc.length - 1]
  if (price > top || price < bottom) return null
  for (let i = 0; i < strikesDesc.length - 1; i++) {
    const a = strikesDesc[i], b = strikesDesc[i + 1]
    if (price <= a && price >= b) return a === b ? i : i + (a - price) / (a - b)
  }
  return null
}

/** Option expiries contributing open interest at a cell (bit mask over `data.expiries[].index`). */
export function maskExpiries(data: GammaSnapshotHeatmapResponse, mask: Num) {
  if (!mask) return []
  return data.expiries.filter(e => Math.floor(mask / 2 ** e.index) % 2 === 1)
}

/** Sessions / snapshots with OI that is new versus the previous snapshot of the same future. */
export function oiNote(column: GammaSnapshotHeatmapColumn) {
  if (!column.oi_base) return `No earlier OI session of ${column.contract} in range: no OI change`
  if (!column.oi_new) return `OI session ${column.oi_trading_date} is the same as the previous snapshot: no new OI (exchange OI is published once per session)`
  return `OI session ${column.oi_trading_date} vs ${column.oi_base.oi_trading_date}`
}

export function fmtOi(value: Num, signed = false) {
  if (value == null || !Number.isFinite(value)) return '—'
  const text = Math.abs(value) >= 10_000 ? new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: 1 }).format(Math.abs(value))
    : Math.round(Math.abs(value)).toLocaleString('en-US')
  return `${value < 0 ? '−' : signed && value > 0 ? '+' : ''}${text}`
}

/** Exposure in the response unit: "$1.2B /1%" or "1,234 fut /$1". */
export function fmtExposure(value: Num, unit: GammaSnapshotHeatmapResponse['unit'], signed = false) {
  if (value == null || !Number.isFinite(value)) return '—'
  const sign = value < 0 ? '−' : signed && value > 0 ? '+' : ''
  const abs = Math.abs(value)
  if (unit === 'futures_1usd') return `${sign}${abs >= 10_000 ? new Intl.NumberFormat('en-US', {
    notation: 'compact',
    maximumFractionDigits: 1
  }).format(abs) : Math.round(abs).toLocaleString('en-US')} fut /$1`
  return `${sign}$${new Intl.NumberFormat('en-US', { notation: 'compact', maximumFractionDigits: abs >= 1e9 ? 2 : 1 }).format(abs)} /1%`
}
