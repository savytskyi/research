import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'

// Published by `python -m scripts.sync_options` (options/volatility/publish.py); SQLite stays the system of record.
// The curve is calculated from the options snapshot of each collection window (config/options.json pipeline.windows),
// so it is stale only when a window has ended without a newer calculation, as options/pipeline.py
// last_completed_window: between windows, overnight and at weekends the last window's curve is current.

/** `timezone` (optional) pins a window to its own wall clock, e.g. 15:45 Europe/Ljubljana beside exchange-time windows. */
type Window = { name: string; start: string; end: string; timezone?: string }
type Schedule = { timezone: string; weekdays: number[]; windows: Window[] }
const DEFAULT_SCHEDULE: Schedule = { timezone: 'America/New_York', weekdays: [0, 1, 2, 3, 4], windows: [
  { name: 'morning', start: '07:15', end: '08:30' }, { name: 'intraday', start: '11:30', end: '13:00' },
  { name: 'post_settlement', start: '14:45', end: '16:45' }] }
const DAY_MS = 86_400_000

/** `pipeline.cadence` (when enabled): evenly spaced snapshot slots from session_start to session_end, about every
 * interval_hours, each window `window_minutes` long but never past the next slot or latest_start. Mirrors
 * options/pipeline.py cadence_windows (tests/optionsSync.test.ts checks the same slots). */
export type Cadence = {
  enabled?: boolean;
  interval_hours?: number;
  session_start?: string;
  session_end?: string;
  latest_start?: string;
  window_minutes?: number
}
const minutes = (hhmm: string) => {
  const [h, m] = hhmm.split(':').map(Number)
  return h * 60 + m
}
const hhmm = (value: number) => `${String(Math.floor(value / 60)).padStart(2, '0')}:${String(value % 60).padStart(2, '0')}`
export function cadenceWindows(cadence: Cadence): Window[] {
  const interval = cadence.interval_hours ?? 3
  const start = minutes(cadence.session_start ?? '08:00'), end = minutes(cadence.session_end ?? '13:30')
  const latest = minutes(cadence.latest_start ?? cadence.session_end ?? '13:30'), length = cadence.window_minutes ?? 45
  // Python round-half-up: floor(x + 0.5)
  const steps = end > start ? Math.max(1, Math.floor((end - start) / (interval * 60) + 0.5)) : 0
  const slots = steps ? Array.from({ length: steps + 1 }, (_, k) => Math.round(start + k * (end - start) / steps)) : [start]
  return slots.map((slot, i) => {
    const stop = Math.min(slot + length, ...(i + 1 < slots.length ? [slots[i + 1]] : []), ...(latest > slot ? [latest] : []))
    const name = i === 0 ? 'morning' : i === slots.length - 1 ? 'post_settlement' : `intraday_${hhmm(slot).replace(':', '')}`
    return { name, start: hhmm(slot), end: hhmm(stop) }
  })
}

async function schedule(root: string): Promise<Schedule> {
  try {
    const pipeline = JSON.parse(await readFile(resolve(root, 'config/options.json'), 'utf8')).pipeline ?? {}
    const plan = { ...DEFAULT_SCHEDULE, ...pipeline }
    return pipeline.cadence?.enabled ? { ...plan, windows: cadenceWindows(pipeline.cadence) } : plan
  } catch { return DEFAULT_SCHEDULE }
}

/** Calendar date (y, m, d, Python weekday 0 = Monday) of `ms` in `zone`. */
function zonedDate(ms: number, zone: string) {
  const parts = Object.fromEntries(new Intl.DateTimeFormat('en-US', { timeZone: zone, year: 'numeric', month: 'numeric', day: 'numeric' })
    .formatToParts(ms).map(part => [part.type, part.value]))
  const [y, m, d] = [Number(parts.year), Number(parts.month), Number(parts.day)]
  return { y, m, d, weekday: (new Date(Date.UTC(y, m - 1, d)).getUTCDay() + 6) % 7 }
}

/** UTC milliseconds of wall-clock `hhmm` on y-m-d in `zone` (DST-correct away from the transition hour). */
function zonedTime(y: number, m: number, d: number, hhmm: string, zone: string) {
  const [h, mi] = hhmm.split(':').map(Number)
  const wall = Date.UTC(y, m - 1, d, h, mi)
  const offset = (ms: number) => {
    const p = Object.fromEntries(new Intl.DateTimeFormat('en-US', {
      timeZone: zone,
      hourCycle: 'h23',
      year: 'numeric',
      month: 'numeric',
      day: 'numeric',
      hour: 'numeric',
      minute: 'numeric'
    })
      .formatToParts(ms).map(part => [part.type, part.value]))
    return Date.UTC(Number(p.year), Number(p.month) - 1, Number(p.day), Number(p.hour), Number(p.minute)) - ms
  }
  return wall - offset(wall - offset(wall))
}

/** Collection windows as UTC [start, end) from `days` days before `now` to `days` after, in time order. */
export function windowsAround(plan: Schedule, now: number, days = 7) {
  const out: { name: string; start: number; end: number }[] = []
  for (const w of plan.windows) {
    const zone = w.timezone || plan.timezone
    for (let back = -days; back <= days; back++) {
      const { y, m, d, weekday } = zonedDate(now + back * DAY_MS, zone)
      if (!plan.weekdays.includes(weekday)) continue
      out.push({ name: w.name, start: zonedTime(y, m, d, w.start, zone), end: zonedTime(y, m, d, w.end, zone) })
    }
  }
  return out.sort((a, b) => a.start - b.start)
}

/** Window-aware freshness of a curve observed at `observed` (UTC ms). */
export function windowFreshness(plan: Schedule, observed: number | null, now: number) {
  const windows = windowsAround(plan, now)
  const completed = windows.filter(w => w.end <= now).at(-1) ?? null
  const open = windows.find(w => w.start <= now && now < w.end) ?? null
  // Inside a window that has no calculation yet, the next one is expected before the window closes.
  const next = open && (observed == null || observed < open.start) ? open : windows.find(w => w.start > now) ?? null
  const stale = observed == null ? null : completed != null && observed < completed.start
  return {
    freshness: observed == null ? 'none' as const : stale ? 'stale' as const : 'current' as const,
    lastDueWindow: completed && { name: completed.name, start: new Date(completed.start).toISOString(), end: new Date(completed.end).toISOString() },
    nextExpected: next && { name: next.name, start: new Date(next.start).toISOString(), end: new Date(next.end).toISOString() },
    freshnessRule: `Stale when a collection window (${plan.windows.map(w => `${w.start}-${w.end} ${w.timezone || plan.timezone}`).join(', ')}, weekdays) has ended without a newer calculation`
  }
}

type Contract = { contract: string; quality: string; flags?: string[]; [key: string]: unknown }
type Generation = {
  schemaVersion: number; id: string; name: string; underlying: string; methodVersion: string; generatedAt: string
  lastAttempt: { runId: number; status: string; calculatedAt: string; error: string | null } | null
  latest: { runId: number; timestamp: string; contracts: Contract[]; [key: string]: unknown } | null
  history: { runId: number; timestamp: string; tradingDate: string; granularity: string; contracts: Contract[] }[]
  /** Schema 2: trading metrics (RV, IV - RV, IV rank/percentile, skew, vol-of-vol, daily history, OVX). */
  metrics?: { daily: unknown[]; [key: string]: unknown }
}

async function generation(root: string, symbol: string): Promise<Generation | null> {
  if (!/^[A-Z]{1,6}$/.test(symbol)) throw new Error('Options underlying not found')
  let data: Generation
  try {
    data = JSON.parse(await readFile(resolve(root, `data/derived/options/volatility_${symbol.toLowerCase()}.json`), 'utf8'))
  }
  catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null
    throw error
  }
  if (![
    1,
    2
  ].includes(data.schemaVersion) || data.id !== 'wti_futures_iv' || data.underlying !== symbol) throw new Error('Invalid options volatility generation')
  return data
}

const unavailable = {
  status: 'unavailable',
  detail: 'No volatility curve calculated yet. Run python -m scripts.sync_options with a live TWS / IB Gateway session.'
}

/** Latest curve with window-aware `freshness` (see windowFreshness), the last collection attempt and the next
 *  expected collection. `lastFailure` is set only when the newest attempt failed, so a genuine failure stays visible
 *  next to a still-current curve. */
export async function loadOptionsVolatility(root: string, symbol = 'CL', now = Date.now()) {
  const data = await generation(root, symbol)
  if (!data) return unavailable
  const { history, ...rest } = data
  const observed = data.latest ? Date.parse(data.latest.timestamp) : null
  const age = observed == null ? null : now - observed
  const attempt = data.lastAttempt
  return {
    ...rest, status: 'available', historyPoints: history.length, ...windowFreshness(await schedule(root), observed, now),
    ageMinutes: age == null ? null : Math.round(age / 60000),
    lastCollectionAt: attempt?.calculatedAt ?? null, lastObservationAt: data.latest?.timestamp ?? null,
    lastFailure: attempt && attempt.status === 'failed' ? { at: attempt.calculatedAt, error: attempt.error } : null
  }
}

/** Curve history, optionally narrowed to one futures contract. */
export async function loadOptionsVolatilityHistory(root: string, symbol = 'CL', contract: string | null = null) {
  const data = await generation(root, symbol)
  if (!data) return { ...unavailable, history: [] }
  if (contract && !/^[A-Z0-9]{2,8}$/.test(contract)) throw new Error('Options contract not found')
  const history = contract
    ? data.history.map(run => ({ ...run, contracts: run.contracts.filter(row => row.contract === contract) })).filter(run => run.contracts.length)
    : data.history
  return { status: 'available', underlying: data.underlying, generatedAt: data.generatedAt, history }
}
