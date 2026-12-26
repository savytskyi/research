// Pure helpers for the CL ATM IV term-structure panel (components/options/OptionsIvTermStructure.tsx).
// Every number comes from /api/options/iv-term-structure; nothing here interpolates or fills a value.
import type { IvTermComparison, IvTermCurve, IvTermPoint, IvTermResponse, IvTermRun, IvTermShape } from '../../shared/types/ivTerm.ts'

export type IvTermAxis = 'dte' | 'date'
export const IV_TERM_RANGES = [14, 30, 60, 90, 180] as const
export type IvTermRange = typeof IV_TERM_RANGES[number]
export const IV_TERM_COLORS = ['#4cc9f0', '#f5b942', '#a78bfa', '#f472b6', '#34d399']
export const IV_TERM_DASH = [undefined, undefined, '6 4', '2 3', '10 4 2 4']
const DAY_MS = 86_400_000
/** Calendar days per trading session: RVn spans n sessions ~ n·365/252 calendar days on the maturity axis. */
export const CALENDAR_PER_SESSION = 365 / 252

export type IvTermPlotPoint = {
  x: number; y: number; seriesKey: string; seriesLabel: string; color: string
  point: IvTermPoint; curve: IvTermCurve; kind: 'iv'
}
export type IvTermSegment = { id: string; seriesKey: string; label: string; color: string; dash?: string; first: boolean; points: IvTermPlotPoint[] }

export const isCurve = (item: IvTermComparison | IvTermCurve): item is IvTermCurve => item.status === 'ok'
export const hasTerm = (response: IvTermResponse | null | undefined): response is Extract<IvTermResponse, { status: 'ok' }> =>
  response?.status === 'ok'

export function dayMs(isoDate: string) {
  return Date.parse(`${isoDate.slice(0, 10)}T00:00:00Z`)
}

/** x of a point: its own days to expiry (continuous maturity axis), or its expiry date (UTC midnight, ms). */
export function xOf(point: IvTermPoint, axis: IvTermAxis) {
  return axis === 'dte' ? point.dte ?? null : dayMs(point.expiry)
}

/** Points inside the maturity filter: DTE <= range, or (date axis) expiry <= latest trading date + range. */
export function inRange(point: IvTermPoint, axis: IvTermAxis, range: number, latestDate: string) {
  if (point.dte == null) return false
  return axis === 'dte' ? point.dte <= range : dayMs(point.expiry) <= dayMs(latestDate) + range * DAY_MS
}

/** Each curve split into contiguous runs of valid points: an expiry without a valid ATM IV breaks the line
 * (a gap), it is never bridged by the chart. Curves are ordered latest first. */
export function termSegments(curves: IvTermCurve[], axis: IvTermAxis, range: number, latestDate: string): IvTermSegment[] {
  const out: IvTermSegment[] = []
  curves.forEach((curve, index) => {
    const color = IV_TERM_COLORS[index % IV_TERM_COLORS.length]
    const dash = IV_TERM_DASH[index % IV_TERM_DASH.length]
    const ordered = curve.points.filter(point => inRange(point, axis, range, latestDate))
      .sort((a, b) => (xOf(a, axis) ?? 0) - (xOf(b, axis) ?? 0))
    let current: IvTermPlotPoint[] = []
    const flush = () => {
      if (current.length) out.push({ id: `${curve.key}:${out.length}`, seriesKey: curve.key, label: curve.label, color, dash,
        first: !out.some(segment => segment.seriesKey === curve.key), points: current })
      current = []
    }
    for (const point of ordered) {
      const x = xOf(point, axis)
      if (point.atm_iv == null || point.quality === 'invalid' || x == null) {
        flush()
        continue
      }
      current.push({ x, y: point.atm_iv, seriesKey: curve.key, seriesLabel: curve.label, color, point, curve, kind: 'iv' })
    }
    flush()
  })
  return out
}

/** Expiries of a curve inside the range without a valid ATM IV, with the reason (shown as gaps). */
export function termGaps(curve: IvTermCurve, axis: IvTermAxis, range: number, latestDate: string) {
  return curve.points.filter(point => (point.atm_iv == null || point.quality === 'invalid') && point.status !== 'options_expired'
    && (point.dte == null || inRange(point, axis, range, latestDate)))
}

export function curvesOf(response: Extract<IvTermResponse, { status: 'ok' }>) {
  return [response.latest, ...response.comparisons.filter(isCurve)]
}

export const fmtPts = (value: number | null | undefined, digits = 1) =>
  value == null || !Number.isFinite(value) ? '—' : `${value > 0 ? '+' : value < 0 ? '−' : '±'}${Math.abs(value).toFixed(digits)} pts`
export const fmtDte = (value: number | null | undefined) => value == null ? '—' : value < 10 ? value.toFixed(1) : value.toFixed(0)
export const utcTime = (iso: string | null | undefined) => iso ? `${iso.slice(0, 10)} ${iso.slice(11, 16)} UTC` : '—'

export function axisTick(value: number, axis: IvTermAxis) {
  if (axis === 'dte') return `${Math.round(value)}d`
  const d = new Date(value)
  return `${d.toLocaleString('en-US', { month: 'short', timeZone: 'UTC' })} ${d.getUTCDate()}`
}

export function runLabel(run: IvTermRun) {
  return `${run.trading_date} · ${run.started_at.slice(
    11,
    16
  )} UTC · ${run.coverage === 'full_chain' ? `full chain (${run.weekly_expiries} weekly)` : 'monthly LO only'}`
}

export const SHAPE_TEXT: Record<string, string> = {
  upward: 'Longer-dated options carry more IV than short-dated. The slope alone says nothing about whether IV is high or low — see the tenor percentiles.',
  flat: 'Short- and long-dated IV within the threshold of each other.',
  inverted: 'Short-dated IV above longer-dated. Typical of a near-term shock or event risk being priced.',
  humped: 'A middle tenor carries more IV than both the front and the back of the curve.',
  dipped: 'A middle tenor carries less IV than both the front and the back of the curve.'
}

const SHAPE_NAME: Record<string, string> = { upward: 'Upward sloping', flat: 'Flat', inverted: 'Inverted', humped: 'Hump-shaped', dipped: 'Dipped' }

/** Short name for the tile value, e.g. "Hump-shaped". */
export function shapeName(shape: IvTermShape) {
  return shape.shape ? SHAPE_NAME[shape.shape] ?? shape.shape : '—'
}

/** One-line description, e.g. "Hump-shaped · front end rising, peak near 30D". */
export function shapeLabel(shape: IvTermShape) {
  if (!shape.shape) return null
  if (shape.shape === 'humped') return `Hump-shaped · front end rising, peak near ${shape.peak}D`
  if (shape.shape === 'dipped') return `Dipped · front end falling, low near ${shape.trough}D`
  return SHAPE_NAME[shape.shape] ?? shape.shape
}

/** Tile subtitle: the measurement behind the label. */
export function shapeBasis(shape: IvTermShape) {
  if (shape.status !== 'ok') return 'not enough tenors'
  if (shape.shape === 'humped') return `${shape.peak}D ${fmtPts(shape.excess)} above both ${shape.short}D and ${shape.long}D`
  if (shape.shape === 'dipped') return `${shape.trough}D ${fmtPts(shape.excess == null ? null : -shape.excess)} below both ${shape.short}D and ${shape.long}D`
  return `${shape.long}D − ${shape.short}D = ${fmtPts(shape.slope)}`
}

export const FLAG_TEXT: Record<string, string> = {
  near_expiry: 'under 2 days to expiry (tiny T magnifies quote noise)',
  single_strike: 'only one side of the ATM bracket quoted',
  wide_atm_spread: 'wide bid/ask at the ATM strikes',
  stale_atm_quote: 'ATM quote far from the expiry reference time',
  sparse_atm_strikes: 'ATM bracketing strikes far apart',
  forward_fallback: 'no futures bid/ask: last/close used as forward',
  underlying_moved: 'futures moved > 1% while the expiry was captured',
  delayed: 'delayed market data',
  frozen: 'frozen market data',
  degraded_leg: 'an interpolation leg is degraded',
  wide_bracket: 'bracketing expiries far apart (coarse interpolation)',
  flat_short_end: 'nearest expiry held flat (no bracket)',
  flat_long_end: 'nearest expiry held flat (no bracket)'
}

export const STATUS_TEXT: Record<string, string> = {
  no_atm_quote: 'no usable two-sided quote at the strikes around the future',
  no_quotes_near_money: 'no option rows near the money',
  no_forward: 'no futures price',
  non_positive_future_price: 'Black–76 requires a strictly positive futures price',
  unverified_expiration: 'option last trading time is unverified',
  options_expired: 'options expired or within the minimum time to last trade',
  not_bracketed: 'no expiry on one side within tolerance (not extrapolated)',
  no_eligible_expiry: 'no expiry with ≥ 2 DTE',
  insufficient_history: 'not enough daily history yet',
  no_current_value: 'no value on the latest date'
}

export const flagText = (flags: string[]) => flags.map(flag => FLAG_TEXT[flag] ?? flag.replaceAll('_', ' '))
export const statusText = (status: string) => STATUS_TEXT[status] ?? status.replaceAll('_', ' ')

/** Comparison selector value -> API token. */
export const COMPARE_PRESETS = [{ value: '-1', label: 'Previous session' }, { value: '-5', label: '5 sessions earlier' }]

/** The daily snapshots (one per trading date) a comparison can be chosen from, newest first. */
export function dailyRuns(runs: IvTermRun[]) {
  return runs.filter(run => run.daily).slice().reverse()
}

/** Realized-volatility markers of one dated contract at their calendar-day horizon (RVn ~ n·365/252 days). */
export function realizedMarkers(realized: Record<string, { value: number | null; status: string; window: number }> | undefined,
  axis: IvTermAxis, latestDate: string, range: number) {
  if (!realized) return []
  return Object.values(realized).filter(rv => rv.status === 'ok' && rv.value != null).map(rv => {
    const days = rv.window * CALENDAR_PER_SESSION
    return { x: axis === 'dte' ? days : dayMs(latestDate) + days * DAY_MS, y: rv.value as number, window: rv.window, days, kind: 'rv' as const }
  }).filter(marker => marker.days <= range)
}
