// Display helpers for the Events & Catalysts screen. Formatting only: every value, tier and status
// comes from /api/events/calendar | catalyst | releases.
import type { CatalystItem, CatalystStatus, Confirmation, ImportanceLevel, ReactionStatus } from '../types/catalysts'

export const IMPORTANCE_LABEL: Record<ImportanceLevel, string> = { routine: 'Routine', notable: 'Notable', high_impact: 'High impact' }
export const IMPORTANCE_STYLE: Record<ImportanceLevel, string> = {
  routine: 'border-edge text-muted',
  notable: 'border-amber/50 text-amber',
  high_impact: 'border-negative/60 text-negative'
}
export const IMPORTANCE_ORDER: ImportanceLevel[] = ['routine', 'notable', 'high_impact']

export const CONFIRMATION_LABEL: Record<Confirmation, string> = {
  confirmed: 'Confirmed', rule: 'Rule', tentative: 'Tentative', estimated: 'Estimated', unknown: 'No date'
}
export const CONFIRMATION_HELP: Record<Confirmation, string> = {
  confirmed: 'Exchange calendar, a schedule override or a hand-entered date confirmed by the publisher (with its URL).',
  rule: "The publisher's fixed weekly rule. Not confirmed for this specific date.",
  tentative: 'A rule date in a holiday week, or a hand-entered date the publisher has not confirmed.',
  estimated: 'A window from the stored release history. Not an official date and never shown as a time.',
  unknown: 'No date can be stated. Irregular events are only shown once a date is entered from the publisher.'
}
export const CONFIRMATION_STYLE: Record<Confirmation, string> = {
  confirmed: 'border-positive/40 text-positive',
  rule: 'border-cyan/40 text-cyan',
  tentative: 'border-amber/50 border-dashed text-amber',
  estimated: 'border-edge border-dashed text-slate-300',
  unknown: 'border-edge border-dashed text-muted'
}

export const STATUS_LABEL: Record<CatalystStatus, string> = {
  upcoming: 'Upcoming', awaiting: 'Awaiting data', overdue: 'Not collected', released: 'Released', past: 'Past', unknown: 'Unscheduled', cancelled: 'Cancelled'
}
export const STATUS_STYLE: Record<CatalystStatus, string> = {
  upcoming: 'text-cyan',
  awaiting: 'text-amber',
  overdue: 'text-negative',
  released: 'text-positive',
  past: 'text-muted',
  unknown: 'text-muted',
  cancelled: 'text-muted'
}

export const REACTION_STATUS: Record<ReactionStatus, string> = {
  ok: 'measured', pending: 'settlement not collected yet', no_prices: 'no settlement history for this period',
  gap: 'sessions missing around the event', before_history: 'before the price history', missing_settlement: 'a contract settlement is missing',
  mixed_sources: 'window spans two price sources'
}

function parts(iso: string, timeZone: string) {
  const format = new Intl.DateTimeFormat('en-US', {
    timeZone,
    weekday: 'short',
    day: '2-digit',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
    timeZoneName: 'short'
  })
  return Object.fromEntries(format.formatToParts(new Date(iso)).map(p => [p.type, p.value]))
}

/** "Wed 28 Oct 10:30 EDT" in any IANA zone; DST comes from the zone database for that date. */
export function zonedTime(iso: string, timeZone: string) {
  const p = parts(iso, timeZone)
  return `${p.weekday} ${p.day} ${p.month} ${p.hour}:${p.minute} ${p.timeZoneName}`
}

export function zonedClock(iso: string, timeZone: string) {
  const p = parts(iso, timeZone)
  return `${p.hour}:${p.minute} ${p.timeZoneName}`
}

/** Calendar day (YYYY-MM-DD) of an item in New York, the exchange's reference zone. Date-only items keep their date. */
export function dayKey(item: Pick<CatalystItem, 'at' | 'date'>) {
  if (item.at) {
    const p = Object.fromEntries(new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York', year: 'numeric', month: '2-digit', day: '2-digit' })
      .formatToParts(new Date(item.at)).map(x => [x.type, x.value]))
    return `${p.year}-${p.month}-${p.day}`
  }
  return item.date ?? 'undated'
}

export function dayLabel(key: string) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(key)) return key
  return new Intl.DateTimeFormat('en-GB', {
    timeZone: 'UTC',
    weekday: 'long',
    day: 'numeric',
    month: 'long',
    year: 'numeric'
  }).format(new Date(`${key}T12:00:00Z`))
}

export function groupByDay<T extends Pick<CatalystItem, 'at' | 'date'>>(items: T[]) {
  const groups = new Map<string, T[]>()
  for (const item of items) {
    const key = dayKey(item)
    groups.set(key, [...(groups.get(key) ?? []), item])
  }
  return [...groups.entries()]
}

/** Primary time text: an ET time, or the estimated window for date-only items. */
export function whenText(item: Pick<CatalystItem, 'at' | 'date' | 'window' | 'confirmation'>) {
  if (item.at) return zonedClock(item.at, 'America/New_York')
  if (item.window && item.window[0] !== item.window[1]) return `≈ ${shortDate(item.window[0])} – ${shortDate(item.window[1])}`
  if (item.date) return item.confirmation === 'estimated' ? `≈ ${shortDate(item.date)}` : 'time not announced'
  return 'no date'
}

export function shortDate(iso: string) {
  return new Intl.DateTimeFormat('en-GB', { timeZone: 'UTC', day: 'numeric', month: 'short' }).format(new Date(`${iso.slice(0, 10)}T12:00:00Z`))
}

export function filterItems(items: CatalystItem[], { types, minImportance }: { types: Set<string> | null; minImportance: ImportanceLevel }) {
  const floor = IMPORTANCE_ORDER.indexOf(minImportance)
  return items.filter(item => (!types || types.has(item.type)) && IMPORTANCE_ORDER.indexOf(item.importance.level) >= floor)
}

export function plain(value: number | null | undefined, digits = 2) {
  if (value == null || !Number.isFinite(value)) return '—'
  return `${value < 0 ? '−' : ''}${Math.abs(value).toLocaleString('en-US', { minimumFractionDigits: digits, maximumFractionDigits: digits })}`
}

export function unitDigits(units: string) {
  return units === 'million barrels' ? 2 : units === 'percentage points' ? 1 : 0
}

export const UNIT_SHORT: Record<string, string> = { 'million barrels': 'mb', 'kb/d': 'kb/d', 'percentage points': 'pp', contracts: 'contracts', rigs: 'rigs' }

export function catalystLink(id: string) {
  return `/catalysts/${id}`
}
