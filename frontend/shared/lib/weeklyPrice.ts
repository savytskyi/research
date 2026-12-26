/** Types and display helpers of the weekly oil price panel (WeeklyPricePanel.tsx, server/weeklyPrice.ts). */

export const NY_TZ = 'America/New_York'

/** One plotted bar: the front contract's 15-min bar (basis intraday) or its daily bar (basis daily). */
export type WeekBar = {
  t: string            // UTC ISO bar start (intraday) or the session date at 00:00Z (daily)
  session: string      // CME session date (18:00 New York rolls to the next day)
  contract: string     // CLZ26
  o: number | null
  h: number | null
  l: number | null
  c: number
  v: number | null
}

export type SessionCoverage = {
  session: string
  /** intraday: 15-min bars stored; daily: only the daily bar exists; missing: neither. */
  basis: 'intraday' | 'daily' | 'missing'
  bars: number
}

export type PricePoint = { price: number; t: string; contract: string }
export type PreviousClose = { price: number; session: string; contract: string }

export type WeekData = {
  monday: string
  friday: string
  /** intraday: 15-min bars; daily: daily closes only (no intraday bar was collected this week). Never mixed. */
  basis: 'intraday' | 'daily'
  bars: WeekBar[]
  sessions: SessionCoverage[]
  contracts: Array<{ contract: string; deliveryMonth: string; expirationDate: string }>
  roll: { from: string; to: string; at: string } | null
  high: PricePoint | null
  low: PricePoint | null
  latest: PricePoint | null
  /** Close of the latest bar's own contract on the last session before this week (IBKR daily bar = settlement). */
  previousClose: PreviousClose | null
  /** Settlement of the latest bar's contract on the latest bar's session, once that session is complete and stored. */
  sessionClose: PreviousClose | null
  /** settlement: sessionClose − previousClose (completed session); latest: latest bar − previousClose (live session). */
  changeBasis: 'settlement' | 'latest'
  change: number | null
  changePct: number | null
  notes: string[]
}

export type WeeklyPriceResponse = {
  product: string
  name: string
  unit: string
  barSize: string
  timezone: string
  generatedAt: string
  thisWeek: WeekData | null
  lastWeek: WeekData | null
  /** End of the newest stored 15-min bar of this product (UTC ISO), or null when none is stored. */
  dataThrough: string | null
  error: string | null
}

function nyParts(at: Date) {
  const parts = new Intl.DateTimeFormat('en-CA', {
    timeZone: NY_TZ, year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', hourCycle: 'h23',
  }).formatToParts(at)
  const get = (type: string) => parts.find(p => p.type === type)?.value ?? '00'
  return { date: `${get('year')}-${get('month')}-${get('day')}`, hour: Number(get('hour')) }
}

export function addDays(day: string, n: number): string {
  const d = new Date(`${day}T12:00:00Z`)
  d.setUTCDate(d.getUTCDate() + n)
  return d.toISOString().slice(0, 10)
}

/** CME session date of an instant: New York date, and from 18:00 New York the next day. */
export function sessionDateOf(at: string | Date): string {
  const { date, hour } = nyParts(typeof at === 'string' ? new Date(at) : at)
  return hour >= 18 ? addDays(date, 1) : date
}

/** Monday of the calendar week containing ``day`` (Sunday belongs to the week before it). */
export function mondayOf(day: string): string {
  const weekday = new Date(`${day}T12:00:00Z`).getUTCDay()
  return addDays(day, weekday === 0 ? -6 : 1 - weekday)
}

export function etTime(utcIso: string): string {
  return new Date(utcIso).toLocaleString('en-US', {
    timeZone: NY_TZ, weekday: 'short', month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit',
  })
}

export function weekdayShort(day: string): string {
  return new Date(`${day}T12:00:00Z`).toLocaleDateString('en-US', { weekday: 'short', timeZone: 'UTC' })
}

export function usd(v: number | null | undefined, signed = false): string {
  if (v == null || !Number.isFinite(v)) return '—'
  const text = `$${Math.abs(v).toFixed(2)}`
  if (!signed) return v < 0 ? `−${text}` : text
  return v > 0 ? `+${text}` : v < 0 ? `−${text}` : text
}

export function pct(v: number | null | undefined): string {
  if (v == null || !Number.isFinite(v)) return '—'
  return `${v > 0 ? '+' : v < 0 ? '−' : ''}${Math.abs(v).toFixed(2)}%`
}

/** One-line coverage summary, e.g. "5 of 5 sessions with 15-min bars" or the sessions without them. */
export function coverageText(week: WeekData): string {
  if (week.basis === 'daily') {
    const missing = week.sessions.filter(s => s.basis === 'missing').map(s => s.session)
    return `Daily closes only: no 15-min bars were collected for ${week.monday}..${week.friday}` +
      (missing.length ? ` · missing sessions: ${missing.join(', ')}` : '')
  }
  const intraday = week.sessions.filter(s => s.basis === 'intraday').length
  const gaps = week.sessions.filter(s => s.basis !== 'intraday').map(s => `${weekdayShort(s.session)} ${s.session.slice(5)}`)
  return `${intraday} of ${week.sessions.length} sessions with 15-min bars` + (gaps.length ? ` · no intraday bars for ${gaps.join(', ')}` : '')
}
