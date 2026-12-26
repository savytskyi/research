import type { DataSource, IbkrFreshness, IbkrFreshnessState, SourceHealth } from '../../shared/types/dataSources'

export type Tone = 'positive' | 'negative' | 'warning' | 'neutral'

/** Label, tone and sort order (most urgent first) of each source health state. */
export const healthMeta: Record<SourceHealth, { label: string; tone: Tone; order: number; help: string }> = {
  failed: { label: 'Application failure', tone: 'negative', order: 0, help: 'The latest collection attempt failed. Expand the source for the reason.' },
  overdue: { label: 'Overdue', tone: 'negative', order: 1, help: 'The expected observations are overdue. Collection retries follow the source schedule.' },
  no_data: { label: 'No data', tone: 'negative', order: 2, help: 'The source has no available observations.' },
  partial: { label: 'Partial coverage', tone: 'warning', order: 4, help: 'Part of the source is collected; some inputs, series or history are missing. Expand the source for coverage.' },
  access_restricted: { label: 'Access restricted', tone: 'warning', order: 5, help: 'The provider has restricted automated access. Previously stored data remain available where collected.' },
  provider_unavailable: { label: 'Provider unavailable', tone: 'warning', order: 5, help: 'The provider is not answering, or reported an outage or rate limit. Collection resumes according to the retry schedule.' },
  capacity_deferred: { label: 'Waiting for capacity', tone: 'warning', order: 5, help: 'The collector is waiting for shared broker capacity. Stored observations remain available.' },
  credentials: { label: 'Authentication or subscription required', tone: 'warning', order: 3, help: 'The provider needs a key, account or subscription that is not configured (see .env.example).' },
  missed: { label: 'Window missed', tone: 'warning', order: 4, help: 'The collection window closed without a snapshot (e.g. TWS/Gateway closed).' },
  awaiting: {
    label: 'Awaiting release',
    tone: 'warning',
    order: 5,
    help: 'The expected observations are still pending. Collection retries follow the source schedule.'
  },
  awaiting_entry: { label: 'Awaiting manual entry', tone: 'warning', order: 5, help: 'No bulletin figures have been entered for the latest scheduled release.' },
  manual_import: { label: 'Manual import required', tone: 'warning', order: 5, help: 'The provider does not permit automated download of a newer file. Download it in a browser and import it; stored data remain available.' },
  due: { label: 'Due', tone: 'neutral', order: 6, help: 'A sync is due and will start on the next scheduler tick.' },
  running: { label: 'Syncing', tone: 'neutral', order: 7, help: 'A sync of this source is running now.' },
  current: { label: 'Healthy', tone: 'positive', order: 8, help: 'Available data are within the expected release lag, or the scheduled check is current.' },
  planned_offline: { label: 'Planned closure', tone: 'neutral', order: 9, help: 'The configured IBKR connection window is closed.' },
  disabled: { label: 'Disabled', tone: 'neutral', order: 10, help: 'New collection is paused. Stored observations remain available.' },
  frozen: { label: 'Frozen', tone: 'neutral', order: 9, help: 'Excluded from scheduled runs (docs/collectors.md); the last collected data is still served.' }
}

export function sortSources(sources: DataSource[]) {
  return [...sources].sort((a, b) => healthMeta[a.health].order - healthMeta[b.health].order || a.name.localeCompare(b.name))
}

export function healthCounts(sources: DataSource[]) {
  const counts = Object.fromEntries(Object.keys(healthMeta).map((key) => [key, 0])) as Record<SourceHealth, number>
  for (const source of sources) counts[source.health] += 1
  return counts
}

const MINUTE = 60_000

/** "in 12 min", "3 h ago", "in 2 d"; null-safe. */
export function relative(value: string | null | undefined, now: number = Date.now()) {
  if (!value) return '—'
  const time = Date.parse(value)
  if (!Number.isFinite(time)) return value
  const diff = time - now
  const minutes = Math.round(Math.abs(diff) / MINUTE)
  const text = minutes < 1 ? 'now' : minutes < 90 ? `${minutes} min` : minutes < 48 * 60 ? `${Math.round(minutes / 60)} h` : `${Math.round(minutes / 1440)} d`
  if (text === 'now') return 'now'
  return diff > 0 ? `in ${text}` : `${text} ago`
}

/** Local wall-clock instant, e.g. "Wed 21 Oct, 16:30". */
export function instant(value: string | null | undefined) {
  if (!value) return '—'
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  return date.toLocaleString(undefined, { weekday: 'short', day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' })
}

/** Date part of an observation ('2026-07' and full timestamps included). */
export function observation(value: string | null | undefined) {
  if (!value) return '—'
  return /^\d{4}-\d{2}$/.test(value) ? value : value.slice(0, value.includes('T') ? 16 : 10).replace('T', ' ')
}

/** What the scheduler does next for the source, in one line. */
export function nextAction(source: DataSource, now: number = Date.now(), tierBusy = false) {
  const schedule = source.schedule
  if (source.health === 'disabled') return 'Collection disabled in settings'
  if (source.health === 'manual_import') return 'Import the downloaded file'
  if (source.manual_entry) return schedule.state === 'awaiting_entry' ? 'Enter bulletin figures' : 'Manual entry'
  if (source.frozen) return 'Not scheduled (frozen)'
  if (source.running) return 'Sync running'
  if (schedule.hold && (source.health === 'provider_unavailable' || source.health === 'access_restricted')) {
    return `Retry ${relative(schedule.hold.until, now)} (${instant(schedule.hold.until)})`
  }
  const ready = !schedule.next_attempt_at || Date.parse(schedule.next_attempt_at) <= now
  if (tierBusy && ['due', 'awaiting', 'failed', 'overdue'].includes(schedule.state) && ready) {
    return `Waiting for the running ${source.tier} sync to finish`
  }
  const next = schedule.next_attempt_at
  switch (schedule.state) {
    case 'planned_offline':
      return `IBKR reopens ${instant(schedule.available_from)} (${relative(schedule.available_from, now)})`
    case 'current':
      return schedule.next_release ? `Next check ${instant(schedule.next_release)} (${relative(schedule.next_release, now)})` : 'Up to date'
    case 'due':
      return 'Sync starts on the next tick'
    case 'awaiting':
    case 'failed':
    case 'overdue':
      return next ? `Retry ${relative(next, now)} (${instant(next)})` : 'Retry pending'
    case 'missed':
      return schedule.next_release ? `Next window ${instant(schedule.next_release)}` : 'Waiting for the next window'
    case 'scheduled':
      return `First release ${instant(schedule.next_release)}`
    default:
      return 'Manual only'
  }
}

/** "8 of 10 series complete" style completeness, or null when the source reports no series. */
export function completeness(source: DataSource) {
  const { series, incomplete_series: incomplete, stale_series: stale } = source.data
  if (!series) return null
  const parts = [`${series - incomplete} of ${series} series without source gaps`]
  if (stale) parts.push(`${stale} stale`)
  return parts.join(', ')
}

/** What the "Collected" column means for this source: our sync, not the source's own gaps. */
export function collectedDetail(source: DataSource) {
  const { series, collected_series: collected, backfill_pending: backfill } = source.data
  if (!series) return null
  const parts = [`${collected} of ${series} series ingested and verified in the latest sync`]
  if (backfill) parts.push('historical backfill still running')
  return parts.join('; ')
}

/** What the "Source coverage" column means: values the publisher filled within each series' span. */
export function coverageDetail(source: DataSource) {
  const { numeric_periods: numeric, expected_periods: expected } = source.data
  if (!expected) return null
  return `${numeric.toLocaleString('en-US')} of ${expected.toLocaleString('en-US')} periods have values between each series' first and last observation; ${completeness(source)}`
}

/** Sources by category; categories keep the order of ``order`` (config/data_sources.json order). */
export function groupByCategory(sources: DataSource[], order: DataSource[] = sources) {
  const groups = new Map<string, DataSource[]>()
  for (const source of order) {
    if (!groups.has(source.category || 'Other')) groups.set(source.category || 'Other', [])
  }
  for (const source of sources) {
    const key = source.category || 'Other'
    groups.set(key, [...(groups.get(key) ?? []), source])
  }
  return [...groups].filter(([, items]) => items.length)
}

export const ibkrDatasets: Record<string, string> = {
  futures: 'Futures curves', settlements: 'Settlements', options_snapshot: 'Options chain', volatility: 'Implied volatility',
  futures_history: 'Daily bars'
}

export const ibkrFreshnessMeta: Record<IbkrFreshnessState, { label: string; tone: Tone }> = {
  current: { label: 'Current', tone: 'positive' },
  stale: { label: 'Stale', tone: 'warning' },
  failing: { label: 'Failing', tone: 'negative' },
  never_run: { label: 'Never run', tone: 'neutral' }
}

/** Datasets in display order, attention first; unknown keys keep their own name. */
export function ibkrRows(freshness: Record<string, IbkrFreshness>) {
  const rank: Record<IbkrFreshnessState, number> = { failing: 0, stale: 1, never_run: 2, current: 3 }
  const order = Object.keys(ibkrDatasets)
  return Object.entries(freshness)
    .map(([id, item]) => ({ id, label: ibkrDatasets[id] ?? id, ...item }))
    .sort((a, b) => rank[a.state] - rank[b.state] || (order.indexOf(a.id) >>> 0) - (order.indexOf(b.id) >>> 0))
}
