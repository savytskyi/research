// Calendarized gamma surface (Options Flow -> Gamma -> panel 11): pure helpers over /api/options/gamma-calendar.
// The API sends calls and puts apart (gross per side, never negative); the sign scenario is applied here, so switching
// between gross, A and B never refetches. One color scale covers every cell of the surface.
import type { GammaCalendarColumn, GammaCalendarExpiry, GammaCalendarResponse, GammaCalendarSides } from '../../shared/types/optionsGamma'

type Num = number | null

export type CalendarSign = 'gross' | 'A' | 'B'
export const CALENDAR_SIGNS: { value: CalendarSign; label: string; hint: string }[] = [
  { value: 'gross', label: 'Gross (unsigned)', hint: 'Calls + puts, every option positive: where gamma would sit. No positioning claim.' },
  {
    value: 'A',
    label: 'A · dealers long C / short P',
    hint: 'Assumed: dealers long every call and short every put in open interest (calls +, puts −) = the Signed GEX Proxy. Open interest does not show this.'
  },
  {
    value: 'B',
    label: 'B · dealers short C / long P',
    hint: 'Assumed: dealers short every call and long every put (calls −, puts +), the mirror of A. Open interest does not show this.'
  }
]
export const CALENDAR_HORIZONS = [7, 14, 30, 45, 60] as const
export const CALENDAR_RANGES = [10, 20, 30] as const
export const CALENDAR_IV_SHIFTS = [-10, -5, 0, 5, 10] as const

export type CalendarLayer = 'surface' | 'total' | 'oi_change' | 'iv_change' | 'contract_set'
export const CALENDAR_CHANGE_LAYERS: { value: Exclude<CalendarLayer, 'surface'>; label: string; hint: string }[] = [
  { value: 'total', label: 'Comparable change', hint: 'Change on qualified matched contracts at the same dates and prices.' },
  { value: 'oi_change', label: 'OI change', hint: 'Reported open-interest changes of contracts in both snapshots, at the previous IV.' },
  { value: 'iv_change', label: 'IV repricing', hint: 'Change of each contract\'s implied volatility, at the current OI.' },
  {
    value: 'contract_set',
    label: 'Listings / not collected',
    hint: 'Contracts only in the current snapshot (listed or newly collected) minus those only in the previous one and still live.'
  }
]

/** Value of one side pair under a sign scenario: gross = C + P, A = C − P, B = P − C. */
export function signed(calls: Num, puts: Num, sign: CalendarSign): Num {
  if (calls == null && puts == null) return null
  const c = calls ?? 0, p = puts ?? 0
  return sign === 'gross' ? c + p : sign === 'A' ? c - p : p - c
}

function sides(data: GammaCalendarResponse, layer: CalendarLayer): GammaCalendarSides | null {
  if (layer === 'surface') return data.calls && data.puts ? { calls: data.calls, puts: data.puts } : null
  return data.comparison ? data.comparison[layer] : null
}

/** Cell [column][row] of a layer. Change layers of the gross view are C + P changes (gross can fall). */
export function cellValue(data: GammaCalendarResponse, layer: CalendarLayer, sign: CalendarSign, col: number, row: number): Num {
  const s = sides(data, layer)
  if (!s) return null
  return signed(s.calls[col]?.[row] ?? null, s.puts[col]?.[row] ?? null, sign)
}

/** Diverging unless the layer is the gross surface itself. */
export function isDiverging(layer: CalendarLayer, sign: CalendarSign) {
  return layer !== 'surface' || sign !== 'gross'
}

/** Global scale bound over the WHOLE surface: the 99.5th percentile of |value| (cells above it are drawn at full
 * intensity and counted), never per column, so dates stay comparable. */
export function scaleBound(data: GammaCalendarResponse, layer: CalendarLayer, sign: CalendarSign) {
  const values: number[] = []
  const cols = data.columns?.length ?? 0, rows = data.rows?.length ?? 0
  for (let c = 0; c < cols; c++) for (let r = 0; r < rows; r++) {
    const v = cellValue(data, layer, sign, c, r)
    if (v != null && v !== 0) values.push(Math.abs(v))
  }
  if (!values.length) return { bound: 0, max: 0, clipped: 0 }
  values.sort((a, b) => a - b)
  const bound = values[Math.min(values.length - 1, Math.floor(values.length * 0.995))]
  return { bound, max: values[values.length - 1], clipped: values.filter(v => v > bound).length }
}

/** Fractional row position (0 = top, highest price) of a price on a descending row axis; null outside. */
export function rowPosition(rowsAsc: number[], price: Num): Num {
  if (price == null || rowsAsc.length < 2) return null
  const step = rowsAsc[1] - rowsAsc[0]
  const lo = rowsAsc[0] - step / 2, hi = rowsAsc[rowsAsc.length - 1] + step / 2
  if (price < lo || price > hi) return null
  return (hi - price) / step
}

/** Days from a column's evaluation instant to an option expiry cut-off (negative = expired). */
export function daysToExpiry(column: Pick<GammaCalendarColumn, 'at'>, expiry: Pick<GammaCalendarExpiry, 'cutoff'>) {
  return (Date.parse(expiry.cutoff) - Date.parse(column.at)) / 86_400_000
}

export function fmtDays(days: number) {
  if (days <= 0) return 'expired'
  return days < 1 ? `${(days * 24).toFixed(1)} h` : `${days.toFixed(days < 10 ? 1 : 0)} d`
}

/** "11-17 LO CLZ6" / "11-18 WL3 CLF7". */
export function expiryLabel(e: Pick<GammaCalendarExpiry, 'option_expiry' | 'trading_class' | 'contract'>, withContract = true) {
  return `${e.option_expiry.slice(4, 6)}-${e.option_expiry.slice(6)} ${e.trading_class}${withContract ? ` ${e.contract}` : ''}`
}

/** Dominant expiries of a cell: [{expiry, share}] (up to two). */
export function dominantOf(data: GammaCalendarResponse, col: number, row: number) {
  const d = data.dominant?.[col]?.[row]
  const out: { expiry: GammaCalendarExpiry; share: number }[] = []
  if (!d || !data.expiries) return out
  for (let i = 0; i + 1 < d.length; i += 2) {
    const e = data.expiries[d[i]]
    if (e) out.push({ expiry: e, share: d[i + 1] })
  }
  return out
}

/** Expiry markers of the horizon: the column holding each cut-off date (and whether it is still live there). */
export function expiryMarkers(data: GammaCalendarResponse) {
  const cols = data.columns ?? []
  return (data.expiries ?? []).flatMap(e => {
    const col = cols.findIndex(c => c.expiring.includes(e.index))
    return col < 0 ? [] : [{ expiry: e, col, live: daysToExpiry(cols[col], e) > 0 }]
  })
}

/** Largest |change| step into / out of an expiry, most significant first. */
export function rankedSteps(data: GammaCalendarResponse, limit = 4) {
  return [...(data.expiry_steps ?? [])]
    .sort((a, b) => Number(b.significant) - Number(a.significant) || Math.abs(b.change ?? 0) - Math.abs(a.change ?? 0))
    .slice(0, limit)
}

/** Expiries ordered by their share of the gross at the reference price now. */
export function topExpiries(data: GammaCalendarResponse, limit = 5) {
  return [...(data.expiries ?? [])].filter(e => (e.share_at_reference ?? 0) > 0)
    .sort((a, b) => (b.share_at_reference ?? 0) - (a.share_at_reference ?? 0)).slice(0, limit)
}

/** Peak of the signed surface under a scenario: A's minimum is B's maximum, etc. */
export function signedPeak(data: GammaCalendarResponse, sign: Exclude<CalendarSign, 'gross'>, side: 'negative' | 'positive') {
  const p = data.peaks
  if (!p) return null
  const a = side === 'negative' ? (sign === 'A' ? p.signed_a_min : p.signed_a_max) : (sign === 'A' ? p.signed_a_max : p.signed_a_min)
  return a ? { ...a, value: sign === 'A' ? a.value : -a.value } : null
}

/** "Wed 11-18" (dates are calendar dates of the evaluation zone, no time zone shift). */
export function fmtDay(date: string, weekday?: string) {
  return `${weekday ? `${weekday} ` : ''}${date.slice(5)}`
}

// Expiration contributions (bar chart above the surface) -------------------------------------------------------

export type ExpiryBarSegment = { expiry: GammaCalendarExpiry; gross: number; share: number | null }
export type ExpiryBar = {
  date: string            // option expiry YYYY-MM-DD
  cutoff: string          // earliest cut-off of the date
  segments: ExpiryBarSegment[]
  gross: number; share: number | null; options: number; openInterest: number
  monthly: boolean; weekly: boolean; capturedAt: string | null
}

/** Current gross gamma by option expiration DATE (x axis), one stacked segment per expiry series (trading class x
 * future) so a date holding a monthly LO and a weekly on another future keeps both visible. Uses the observed-IV
 * `current` block; falls back to gross_at_reference for payloads without it. */
export function expiryBars(data: GammaCalendarResponse): ExpiryBar[] {
  const byDate = new Map<string, ExpiryBar>()
  for (const e of data.expiries ?? []) {
    const gross = e.current?.gross ?? e.gross_at_reference ?? 0
    const share = e.current ? e.current.share : e.share_at_reference
    const date = `${e.option_expiry.slice(0, 4)}-${e.option_expiry.slice(4, 6)}-${e.option_expiry.slice(6, 8)}`
    const bar = byDate.get(date) ?? {
      date,
      cutoff: e.cutoff,
      segments: [],
      gross: 0,
      share: null,
      options: 0,
      openInterest: 0,
      monthly: false,
      weekly: false,
      capturedAt: null
    }
    bar.segments.push({ expiry: e, gross, share })
    bar.gross += gross
    bar.share = share == null ? bar.share : (bar.share ?? 0) + share
    bar.options += e.contracts
    bar.openInterest += e.open_interest
    if (e.monthly) bar.monthly = true
    else bar.weekly = true
    if (e.cutoff < bar.cutoff) bar.cutoff = e.cutoff
    const at = e.current?.captured_at ?? null
    if (at && (!bar.capturedAt || at > bar.capturedAt)) bar.capturedAt = at
    byDate.set(date, bar)
  }
  for (const bar of byDate.values()) bar.segments.sort((a, b) => Number(b.expiry.monthly) - Number(a.expiry.monthly) || b.gross - a.gross)
  return [...byDate.values()].sort((a, b) => a.date.localeCompare(b.date))
}

/** The next major expiration after the snapshot: the first monthly (LO) series still live at capture, else (weekly-only
 * selections) the live series with the most current gamma among the next expiration date. Its current share and, kept
 * apart, the modeled before/after step at the reference (frozen OI) when it falls inside the horizon. */
export function nextMajorExpiry(data: GammaCalendarResponse) {
  const captured = data.snapshot?.captured_at
  const live = (data.expiries ?? []).filter(e => !captured || Date.parse(e.cutoff) > Date.parse(captured))
    .sort((a, b) => a.cutoff.localeCompare(b.cutoff))
  const monthly = live.find(e => e.monthly)
  const first = live[0]
  const expiry = monthly ?? (first ? live.filter(e => e.option_expiry === first.option_expiry)
    .sort((a, b) => (b.current?.gross ?? 0) - (a.current?.gross ?? 0))[0] : undefined)
  if (!expiry) return null
  const step = (data.expiry_steps ?? []).find(s => s.expiry === expiry.index) ?? null
  return {
    expiry,
    monthly: !!monthly,
    gross: expiry.current?.gross ?? expiry.gross_at_reference,
    share: expiry.current?.share ?? expiry.share_at_reference,
    step
  }
}

/** "14:30 ET" / "09:00 ET" of an instant, in New York time. */
export function fmtEt(iso: string) {
  return `${new Date(iso).toLocaleTimeString('en-GB', { hour: '2-digit', minute: '2-digit', hour12: false, timeZone: 'America/New_York' })} ET`
}

/** Expiry-day annotation of a column: the expiries whose cut-off falls on this column's date AND that are still live
 * at its valuation instant (09:00 ET; the snapshot column: each option's capture time), with the time left. */
export function expiryDayNote(data: GammaCalendarResponse, col: number) {
  const column = data.columns?.[col]
  if (!column) return null
  const items = column.expiring.map(i => data.expiries?.[i]).filter((e): e is GammaCalendarExpiry => !!e)
    .map(e => ({ expiry: e, hoursLeft: daysToExpiry(column, e) * 24 })).filter(x => x.hoursLeft > 0)
  if (!items.length) return null
  const shift = data.model?.iv_shift ?? 0
  const valuation = col === 0 ? `the snapshot (options at their capture time, ${fmtEt(column.at)})` : `the model's ${fmtEt(column.at)} valuation`
  const series = items.map(x => `${expiryLabel(x.expiry)} (cut-off ${fmtEt(x.expiry.cutoff)}, ${x.hoursLeft.toFixed(1)} h left)`).join(', ')
  const frozen = shift ? `OI frozen; IV shifted ${shift > 0 ? '+' : '−'}${Math.abs(shift)} vol points in parallel (scenario).` : 'OI and IV are frozen at the snapshot unless a volatility scenario is selected.'
  return {
    items,
    short: `Expiry day: ${items.map(x => expiryLabel(x.expiry, false)).join(', ')} still included at ${fmtEt(column.at)}`,
    text: `Expiry day. This column is ${valuation}; ${series} ${items.length === 1 ? 'is' : 'are'} still included then. `
      + `Near expiry, gamma depends strongly on the time left, the price and the IV, so it can change materially before expiration. ${frozen}`
  }
}
