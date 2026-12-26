// Options Flow -> Data & Sync view helpers: /api/options/sync-status (options/sync_history.py) shaped for display.
// Times are shown in the dashboard's local zone (Europe/Ljubljana); the collection windows are in New York time.
import type { ScheduledSlot, SlotStatus } from '../../shared/types/optionsGamma'
import { slotState } from './optionsGammaHeatmap.ts'

export type SyncAttempt = {
  at: string
  trigger: 'scheduled' | 'manual' | 'cli' | string
  status: 'ok' | 'partial' | 'failed' | 'skipped' | 'busy' | 'error' | string
  run_id?: number | null
  trading_date?: string | null
  window?: string | null
  started_at?: string | null
  contracts?: number | null
  complete?: number | null
  partial?: number | null
  failed?: number | null
  duration_seconds?: number | null
  error?: string | null
}

/** options/quote_quality.py: the unchanged all-listed near-money quote share and, beside it, the share after excluding
 *  expiry groups that rule `rule` proves inactive. Diagnostic only: it never changes a run's status. */
export type QuoteQuality = {
  rule: string; minimum: number; quality: 'ok' | 'inactive_listings' | 'degraded' | null
  all_listed: { quotes: number; contracts: number; share: number | null; meets_minimum: boolean }
  active_market: { quotes: number; contracts: number; share: number | null; meets_minimum: boolean
    excluded: Array<{ expiry: string; trading_class: string; contracts: number; near_money_contracts: number; first_seen: string; reasons: string[] }> }
}

export type CoverageRun = {
  id: number; started_at: string; finished_at: string | null; status: string; usable: boolean
  observations: number; complete: number; contracts_requested: number | null; error: string | null
  quote_quality?: QuoteQuality | { error: string }
}
export type CoverageDay = { date: string; runs: CoverageRun[]; usable: number; observations: number }

export type OptionsSyncStatus = {
  generated_at: string
  local_timezone: string
  running: { pid: number; trigger: string; started_at: string } | null
  tws: {
    host: string;
    port: number;
    reachable: boolean | null;
    expected_offline?: boolean;
    checked_at: string;
    last_reachable_at: string | null;
    unreachable_since: string | null;
    detail: string | null
  } | null
  schedule: {
    weekdays: number[]
    windows: Array<{ name: string; start: string; end: string; timezone: string }>
    upcoming: Array<{ name: string; start: string; end: string; timezone: string }>
  }
  /** scheduled slots of the last two exchange dates (newest first) with their state; absent from an older API */
  slots?: Array<ScheduledSlot & { date: string }>
  attempts: SyncAttempt[]
  last_success: SyncAttempt | null
  coverage: CoverageDay[]
}

export type Tone = 'positive' | 'negative' | 'warning' | 'neutral'

/** Badge label and tone for an attempt status. */
export function attemptMeta(status: string): { label: string; tone: Tone } {
  if (status === 'ok') return { label: 'Worked', tone: 'positive' }
  if (status === 'partial') return { label: 'Partial', tone: 'warning' }
  if (status === 'skipped') return { label: 'TWS unreachable', tone: 'negative' }
  if (status === 'busy') return { label: 'Already running', tone: 'neutral' }
  return { label: status === 'error' ? 'Error' : 'Failed', tone: 'negative' }
}

/** Badge for a scheduled slot's state; failed/missed only once the window has closed (slotState). */
export function slotMeta(status: SlotStatus): { label: string; tone: Tone } {
  switch (status) {
    case 'completed': return { label: 'Completed', tone: 'positive' }
    case 'running': return { label: 'Running', tone: 'warning' }
    case 'open': return { label: 'Window open', tone: 'neutral' }
    case 'upcoming': return { label: 'Upcoming', tone: 'neutral' }
    case 'failed': return { label: 'Failed', tone: 'negative' }
    case 'missed': return { label: 'Missed', tone: 'negative' }
  }
}

/** Why a slot's attempts failed: TWS connectivity vs IBKR line contention vs the collection itself. */
export function slotCause(slot: ScheduledSlot) {
  const kinds = new Set((slot.attempts ?? []).map(a => a.kind))
  return [kinds.has('tws') ? 'TWS not reachable' : '', kinds.has('lines_busy') ? 'IBKR market-data lines busy' : '',
    kinds.has('collection') ? 'no usable chain' : ''].filter(Boolean).join(', ')
}

export function slotRows(slots: Array<ScheduledSlot & { date: string }>, now = Date.now()) {
  return slots.map(slot => ({ ...slot, state: slotState(slot, now) }))
}

export function triggerLabel(trigger: string) {
  return trigger === 'manual' ? 'Manual (dashboard)' : trigger === 'cli' ? 'Manual (terminal)' : trigger === 'stored' ? 'Stored run' : 'Scheduled'
}

/** "Thu 05 Nov 15:45" in `zone`. */
export function localTime(iso: string | null | undefined, zone: string, withDay = true) {
  if (!iso) return '—'
  const ms = Date.parse(iso)
  if (Number.isNaN(ms)) return '—'
  return new Intl.DateTimeFormat('en-GB', { timeZone: zone, hourCycle: 'h23', hour: '2-digit', minute: '2-digit',
    ...(withDay ? { weekday: 'short', day: '2-digit', month: 'short' } : {}) }).format(ms).replace(',', '')
}

/** Calendar rows from the newest stored day back `days` weekdays (or to the first stored day): days without any
 *  snapshot are kept as explicit gaps so missing data is visible. */
export function calendarRows(coverage: CoverageDay[], today: string, days = 30): Array<CoverageDay & { gap: boolean; weekday: string }> {
  const byDate = new Map(coverage.map(d => [d.date, d]))
  const first = coverage.length ? coverage[coverage.length - 1].date : today
  const out: Array<CoverageDay & { gap: boolean; weekday: string }> = []
  const cursor = new Date(`${today}T12:00:00Z`)
  while (out.length < days) {
    const date = cursor.toISOString().slice(0, 10)
    if (date < first) break
    const weekday = cursor.getUTCDay()
    if (weekday !== 0 && weekday !== 6) {
      const day = byDate.get(date)
      out.push({ ...(day ?? { date, runs: [], usable: 0, observations: 0 }), gap: !day || (day.usable === 0 && !day.runs.some(r => r.status === 'running')),
        weekday: ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'][weekday] })
    }
    cursor.setUTCDate(cursor.getUTCDate() - 1)
  }
  return out
}

/** Today's date (YYYY-MM-DD) in `zone`. */
export function todayIn(zone: string, now = Date.now()) {
  return new Intl.DateTimeFormat('en-CA', { timeZone: zone, year: 'numeric', month: '2-digit', day: '2-digit' }).format(now)
}

export function windowLabel(w: { start: string; end: string; timezone: string }, localZone: string) {
  return w.timezone === localZone ? `${w.start}–${w.end} local` : `${w.start}–${w.end} ${w.timezone.split('/').pop()?.replace('_', ' ')}`
}
