/**
 * Weekly oil price panel (/api/pricing/week-price?product=CL|BZ): This Week and Last Week of the front contract.
 *
 * Inputs (ibkr.duckdb via `python -m backend.markets.pricing.weekly_price_rows`): futures_intraday_bars (15-min bars,
 * pricing/futures_intraday.py) and futures_daily_bars (IBKR daily bar per contract and session; its close equals the CME settlement in every
 * cross-checked session, pricing/forward_curve.py).
 *
 * Rules:
 * - One series: at each bar time the front contract, i.e. the stored contract with the nearest last trade day not
 *   before the bar's session (the roll rule of every CL1 series). Contracts are never interleaved; a roll inside the
 *   week is reported with its first bar.
 * - Basis is intraday when the week has any 15-min bar; otherwise daily closes of the front contract, labelled as such.
 *   The two are never mixed: a session without 15-min bars is listed as a gap, not filled with its daily close.
 * - Previous close: the latest bar's own contract on the last session before Monday (within 7 days). A different
 *   contract is never substituted; without it there is no weekly change.
 */
import { pythonCli, type PythonRunner } from '../infra/pythonCli.ts'
import {
  addDays, etTime, mondayOf, NY_TZ, sessionDateOf,
  type PreviousClose, type PricePoint, type SessionCoverage, type WeekBar, type WeekData, type WeeklyPriceResponse,
} from '../../shared/lib/weeklyPrice.ts'

export type IntradayRow = {
  bar_time: string; contract_id: string; delivery_month: string; expiration_date: string
  open: number | null; high: number | null; low: number | null; close: number; volume: number | null
}
export type DailyRow = {
  session_date: string; contract_id: string; delivery_month: string; expiration_date: string
  open: number | null; high: number | null; low: number | null; close: number; volume: number | null
}

const NAMES: Record<string, string> = { CL: 'WTI (NYMEX CL)', BZ: 'Brent last day financial (NYMEX BZ)' }
const BAR_MS = 15 * 60_000

/** ISO date from IBKR's YYYYMMDD or an ISO date. */
export function isoDay(value: string): string {
  return /^\d{8}$/.test(value) ? `${value.slice(0, 4)}-${value.slice(4, 6)}-${value.slice(6, 8)}` : value.slice(0, 10)
}

/** Front-contract series of the intraday rows (any order); at most one bar per bar time.
 *
 * Per session the front is the contract with the nearest last trade day not before the session. A bar time without a
 * front bar is a gap (the front did not trade in those 15 minutes), never filled from the next contract; only on the
 * front's last trade day, after its final bar, does the series continue with the next contract (the roll). */
export function frontSeries(rows: IntradayRow[], rollWithinExpirySession = true): WeekBar[] {
  const bySession = new Map<string, Map<string, Map<string, IntradayRow>>>() // session -> contract -> time -> row
  const expiry = new Map<string, string>()
  for (const r of rows) {
    const t = new Date(r.bar_time).toISOString()
    const session = sessionDateOf(t)
    expiry.set(r.contract_id, isoDay(r.expiration_date))
    const contracts = bySession.get(session) ?? new Map<string, Map<string, IntradayRow>>()
    bySession.set(session, contracts)
    const times = contracts.get(r.contract_id) ?? new Map<string, IntradayRow>()
    contracts.set(r.contract_id, times)
    times.set(t, r)
  }
  const out: WeekBar[] = []
  for (const session of [...bySession.keys()].sort()) {
    const contracts = bySession.get(session)!
    const live = [...contracts.keys()].filter(c => expiry.get(c)! >= session).sort((a, b) => expiry.get(a)!.localeCompare(expiry.get(b)!))
    if (!live.length) continue
    const [front, next] = live
    const frontBars = contracts.get(front)!
    const frontLast = [...frontBars.keys()].sort().at(-1)!
    const expiresToday = expiry.get(front) === session
    const times = new Set<string>(frontBars.keys())
    if (rollWithinExpirySession && expiresToday && next) for (const t of contracts.get(next)!.keys()) if (t > frontLast) times.add(t)
    for (const t of [...times].sort()) {
      const row = frontBars.get(t) ?? contracts.get(next!)!.get(t)!
      out.push({ t, session, contract: row.contract_id, o: row.open, h: row.high, l: row.low, c: row.close, v: row.volume })
    }
  }
  return out
}

/** Front contract's daily bar per session: {session: row}. */
export function dailyFront(rows: DailyRow[]): Map<string, DailyRow> {
  const out = new Map<string, DailyRow>()
  for (const r of rows) {
    if (isoDay(r.expiration_date) < r.session_date) continue
    const have = out.get(r.session_date)
    if (!have || isoDay(r.expiration_date) < isoDay(have.expiration_date)) out.set(r.session_date, r)
  }
  return out
}

function extreme(bars: WeekBar[], pick: 'high' | 'low'): PricePoint | null {
  let best: PricePoint | null = null
  for (const b of bars) {
    const v = pick === 'high' ? (b.h ?? b.c) : (b.l ?? b.c)
    if (best == null || (pick === 'high' ? v > best.price : v < best.price)) best = { price: v, t: b.t, contract: b.contract }
  }
  return best
}

/** One week (Monday..Friday sessions) from the product's rows. ``today``: the current session date. */
export function buildWeek(monday: string, intraday: IntradayRow[], daily: DailyRow[], today: string, missingSessions: string[] = []): WeekData | null {
  const friday = addDays(monday, 4)
  const inWeek = (s: string) => s >= monday && s <= friday
  const intradayBars = frontSeries(intraday).filter(b => inWeek(b.session))
  const fronts = dailyFront(daily)
  const notes: string[] = []
  let basis: WeekData['basis'] = 'intraday'
  let bars = intradayBars
  if (!bars.length) {
    basis = 'daily'
    bars = [...fronts.entries()].filter(([s]) => inWeek(s)).sort(([a], [b]) => a.localeCompare(b)).map(([session, r]) => ({
      t: `${session}T00:00:00.000Z`, session, contract: r.contract_id, o: r.open, h: r.high, l: r.low, c: r.close, v: r.volume,
    }))
    if (!bars.length) return null
    notes.push('No 15-min bars were collected for this week; the chart shows one daily close per session, not intraday prices.')
  }
  // Sessions: every session with a daily or intraday bar, plus today's session while it trades.
  const counts = new Map<string, number>()
  for (const b of intradayBars) counts.set(b.session, (counts.get(b.session) ?? 0) + 1)
  const sessionSet = new Set<string>([...counts.keys(), ...[...fronts.keys()].filter(inWeek), ...missingSessions.filter(inWeek)])
  if (inWeek(today) && basis === 'intraday') sessionSet.add(today)
  const sessions: SessionCoverage[] = [...sessionSet].filter(s => s <= today).sort().map(session => ({
    session, bars: counts.get(session) ?? 0,
    basis: counts.get(session) ? 'intraday' : fronts.has(session) ? 'daily' : 'missing',
  }))
  // Contracts and roll.
  const meta = new Map<string, { deliveryMonth: string; expirationDate: string }>()
  for (const r of [...intraday, ...daily]) meta.set(r.contract_id, { deliveryMonth: r.delivery_month, expirationDate: isoDay(r.expiration_date) })
  const order: string[] = []
  for (const b of bars) if (order.at(-1) !== b.contract) order.push(b.contract)
  const contracts = [...new Set(order)].map(contract => ({ contract, ...(meta.get(contract) ?? { deliveryMonth: '', expirationDate: '' }) }))
  let roll: WeekData['roll'] = null
  for (let i = 1; i < bars.length; i++) {
    if (bars[i].contract !== bars[i - 1].contract) {
      roll = { from: bars[i - 1].contract, to: bars[i].contract, at: bars[i].t }
      break
    }
  }
  if (roll) {
    const at = basis === 'daily' ? roll.at.slice(0, 10) : `${etTime(roll.at)} New York`
    notes.push(`Front contract changed from ${roll.from} to ${roll.to} on ${at}. High and low cover all plotted contracts.`)
  }
  const last = bars.at(-1)!
  const latest: PricePoint = { price: last.c, t: last.t, contract: last.contract }
  // Previous close: same contract, newest session before Monday, within 7 days.
  let previousClose: PreviousClose | null = null
  for (const r of daily) {
    if (r.contract_id !== latest.contract || r.session_date >= monday || r.session_date < addDays(monday, -7)) continue
    if (!previousClose || r.session_date > previousClose.session) previousClose = { price: r.close, session: r.session_date, contract: r.contract_id }
  }
  if (!previousClose) notes.push(`No stored close of ${latest.contract} in the week before ${monday}; weekly change unavailable.`)
  // A completed session compares settlement with settlement; a live one compares the latest 15-min bar.
  const settled = daily.find(r => r.contract_id === latest.contract && r.session_date === last.session)
  const sessionClose: PreviousClose | null = settled ? { price: settled.close, session: settled.session_date, contract: settled.contract_id } : null
  const changeBasis: WeekData['changeBasis'] = sessionClose ? 'settlement' : 'latest'
  const change = previousClose ? (sessionClose?.price ?? latest.price) - previousClose.price : null
  return {
    monday, friday, basis, bars, sessions, contracts, roll,
    high: extreme(bars, 'high'), low: extreme(bars, 'low'), latest, previousClose, sessionClose, changeBasis,
    change, changePct: change != null && previousClose && previousClose.price !== 0 ? (change / previousClose.price) * 100 : null, notes,
  }
}

/** This/last week Monday at ``now`` (Saturday and Sunday before 18:00 New York still show the week just ended). */
export function weekMondays(now: Date): { today: string; thisMonday: string; lastMonday: string } {
  const today = sessionDateOf(now)
  const thisMonday = mondayOf(today)
  return { today, thisMonday, lastMonday: addDays(thisMonday, -7) }
}

export function buildResponse(product: string, intraday: IntradayRow[], daily: DailyRow[], now: Date, missingSessions: string[] = []): WeeklyPriceResponse {
  const { today, thisMonday, lastMonday } = weekMondays(now)
  const newest = intraday.reduce<string | null>((m, r) => (m == null || r.bar_time > m ? r.bar_time : m), null)
  return {
    product, name: NAMES[product] ?? product, unit: 'USD/bbl', barSize: '15 mins', timezone: NY_TZ,
    generatedAt: now.toISOString(),
    thisWeek: buildWeek(thisMonday, intraday, daily, today, missingSessions),
    lastWeek: buildWeek(lastMonday, intraday, daily, today, missingSessions),
    dataThrough: newest ? new Date(new Date(newest).getTime() + BAR_MS).toISOString() : null,
    error: null,
  }
}

export const runWeeklyPricePython = pythonCli('', { maxBuffer: 32 * 1024 * 1024, timeout: 60_000 })

type RowsEnvelope = { ok: true; data: { intraday: IntradayRow[]; daily: DailyRow[]; missingSessions?: string[] } }
  | { ok: false; status: number; error: string }

export async function loadWeeklyPrice(root: string, product: string, now = new Date(),
  run: PythonRunner = runWeeklyPricePython, signal?: AbortSignal): Promise<WeeklyPriceResponse> {
  const empty = (error: string): WeeklyPriceResponse => ({
    product, name: NAMES[product] ?? product, unit: 'USD/bbl', barSize: '15 mins', timezone: NY_TZ,
    generatedAt: now.toISOString(), thisWeek: null, lastWeek: null, dataThrough: null, error,
  })
  try {
    const { lastMonday } = weekMondays(now)
    const stdout = await run(['-m', 'backend.markets.pricing.weekly_price_rows', product, `${addDays(lastMonday, -2)}T00:00:00+00:00`,
      addDays(lastMonday, -7), addDays(lastMonday, 13)], root, undefined, signal)
    let envelope: RowsEnvelope
    try {
      envelope = JSON.parse(stdout)
    } catch {
      return empty('Weekly price unavailable: invalid response')
    }
    if (!envelope.ok) return empty(`Weekly price unavailable: ${envelope.error}`)
    return buildResponse(product, envelope.data.intraday, envelope.data.daily, now, envelope.data.missingSessions)
  } catch (err) {
    signal?.throwIfAborted()
    return empty(`Weekly price unavailable: ${err instanceof Error ? err.message : String(err)}`)
  }
}
