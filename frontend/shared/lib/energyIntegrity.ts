import { releaseStatus, scheduleForEnergySource, type ReleaseCalendars } from './releaseSchedule.ts'
import type { EnergyFrequency, EnergySeries } from '../types/energy.ts'

/** Sources no longer collected. Their retained archives are neither current data nor failed collection. */
export const RETIRED_SOURCES: ReadonlySet<string> = new Set(['FRED'])

/** Exact calendar counterpart; February 29 has no prior-year observation. */
export function priorYear(value: string, frequency: EnergyFrequency) {
  const d = new Date(value)
  if (frequency === 'weekly') d.setUTCDate(d.getUTCDate() - 364)
  else {
    const month = d.getUTCMonth()
    d.setUTCFullYear(d.getUTCFullYear() - 1)
    if (d.getUTCMonth() !== month) return null
  }
  return frequency === 'hourly' ? d.toISOString().replace('.000Z', '+00:00') : d.toISOString().slice(0, 10)
}

/** A window boundary, unlike a YoY counterpart, clamps to February 28. */
export function fiveYearCutoff(value: string) {
  const d = new Date(value), month = d.getUTCMonth()
  d.setUTCFullYear(d.getUTCFullYear() - 5)
  if (d.getUTCMonth() !== month) d.setUTCDate(0)
  return d.toISOString().slice(0, 10)
}

/** ``calendars``: the backend's release instants (server/dataSources.ts loadReleaseCalendars), so a holiday-delayed
 *  release is expected when the scheduler expects it; without them the plain weekday rule applies. */
export function freshness(meta: EnergySeries, now = Date.now(), calendars: ReleaseCalendars = {}): EnergySeries {
  const latest = meta.summary?.latest_date
  if (RETIRED_SOURCES.has(meta.source)) {
    return { ...meta, summary: null, stale: true, freshness_status: 'missing',
      sync_status: 'retired', next_release_expected_at: undefined, next_release_overdue_at: undefined }
  }
  const age = latest ? now - Date.parse(latest) : NaN
  const threshold = meta.stale_after_days * 86400000
  const schedule = meta.source && meta.frequency ? scheduleForEnergySource(meta.source, meta.frequency, meta.source_series_id) : null
  const expected = Date.parse(meta.next_release_expected_at ?? '')
  const overdue = Date.parse(meta.next_release_overdue_at ?? '')
  const release = Number.isFinite(expected) && Number.isFinite(overdue)
    ? { expectedAt: meta.next_release_expected_at, state: now >= overdue ? 'overdue' as const : now >= expected ? 'awaiting' as const : 'current' as const }
    : schedule && latest && Number.isFinite(age) ? releaseStatus(schedule, latest, now, calendars[schedule]) : null
  const status = !latest ? 'missing' : !Number.isFinite(age) || (!release && (!Number.isFinite(threshold) || threshold <= 0)) ? 'invalid'
    : age < 0 ? 'future' : release ? (release.state === 'overdue' ? 'stale' : 'fresh') : age > threshold ? 'stale' : 'fresh'
  return { ...meta, stale: status !== 'fresh', freshness_status: status,
    ...(release ? { release_state: release.state, next_release_expected_at: release.expectedAt } : {}) }
}
