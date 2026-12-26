import { fetchJson, withTimeout } from './http.ts'
import type { TimePoint } from '../../shared/types/data.ts'
import type { PortWatchEvent, PortWatchOverview, PortWatchSeries, PortWatchSeriesKind, PortWatchSeriesRow } from '../../shared/types/portwatch.ts'

const DAY = 86_400_000

async function json<T>(url: string, signal?: AbortSignal): Promise<T> {
  return fetchJson(url, { cache: 'no-store', signal: withTimeout(60_000, signal), failure: 'PortWatch data could not be loaded' })
}

export const portwatchApi = {
  overview: (signal?: AbortSignal) => json<PortWatchOverview>('/api/energy/portwatch', signal),
  series: (dataset: PortWatchSeriesKind, id: string, signal?: AbortSignal) =>
    json<PortWatchSeries>(`/api/energy/portwatch/series?dataset=${encodeURIComponent(dataset)}&id=${encodeURIComponent(id)}`, signal)
}

export const fieldLabels: Record<string, string> = {
  portcalls_tanker: 'Tanker port calls', export_tanker: 'Tanker exports (est.)', import_tanker: 'Tanker imports (est.)',
  portcalls: 'All port calls', n_tanker: 'Tanker transits', capacity_tanker: 'Tanker transit volume (est.)',
  n_total: 'All transits', capacity: 'All transit volume (est.)'
}

export const seriesFields: Record<PortWatchSeriesKind, string[]> = {
  chokepoints: ['n_tanker', 'capacity_tanker', 'n_total', 'capacity'],
  ports: ['portcalls_tanker', 'export_tanker', 'import_tanker', 'portcalls'],
  groups: ['export_tanker', 'portcalls_tanker', 'import_tanker', 'portcalls']
}

export function unitFor(field: string) {
  if (field.startsWith('capacity') || field.startsWith('export') || field.startsWith('import')) return 'metric_tonnes'
  return field.startsWith('n_') ? 'transits/day' : 'calls/day'
}

/** Whole UTC days between an observation date and now; null when unknown or in the future. */
export function ageDays(date: string, now = Date.now()): number | null {
  const at = Date.parse(`${date}T00:00:00Z`)
  if (!date || Number.isNaN(at) || at > now) return null
  return Math.floor((now - at) / DAY)
}

export function freshnessState(date: string, freshnessDays: number, now = Date.now()): 'fresh' | 'stale' | 'unknown' {
  const age = ageDays(date, now)
  return age == null ? 'unknown' : age > freshnessDays ? 'stale' : 'fresh'
}

/** Open-ended events (no end date) are ongoing; an end date in the future is still ongoing. */
export function isOngoing(event: PortWatchEvent, now = Date.now()) {
  return !event.to_at || Date.parse(event.to_at) >= now
}

export function eventsFor(events: PortWatchEvent[], ids: string[]) {
  const wanted = new Set(ids)
  return events.filter(event => event.affected_ids.split(';').some(id => wanted.has(id)))
}

export function chartPoints(rows: PortWatchSeriesRow[], field: string, rangeDays: number): TimePoint[] {
  const last = rows.at(-1)
  const cutoff = last && rangeDays ? Date.parse(last.date) - (rangeDays - 1) * DAY : -Infinity
  const number = (value: PortWatchSeriesRow[string]) => typeof value === 'number' && Number.isFinite(value) ? value : null
  return rows.filter(row => Date.parse(row.date) >= cutoff).map(row => ({
    date: row.date, value: number(row[field]), avg7: number(row[`${field}_7d`]), avg30: number(row[`${field}_30d`]),
    prior: number(row[`${field}_7d_prior_year`]), yoy: number(row[`${field}_7d_yoy_pct`]),
    provisional: row.provisional === true, complete: row.complete !== false
  }))
}

export function latestMovement(latest: Record<string, number | null>, field: string) {
  return { avg7: latest[`${field}_7d`] ?? null, yoy: latest[`${field}_7d_yoy_pct`] ?? null, z: latest[`${field}_7d_z1y`] ?? null }
}

export function collectionStatus(overview: PortWatchOverview, dataset: string) {
  const poll = overview.health.poll_status
  if (typeof poll === 'string' && ['permission_required', 'disabled', 'unavailable', 'failed'].includes(poll)) return poll
  return overview.datasets[dataset]?.status || 'unknown'
}

export function datasetSummary(overview: PortWatchOverview, now = Date.now()) {
  return (['chokepoints', 'ports'] as const).map(dataset => {
    const last = overview.dataset_dates[dataset]?.last_date || ''
    return { dataset, last, age: ageDays(last, now), state: freshnessState(last, overview.freshness_days, now),
      collector: collectionStatus(overview, dataset), status: overview.datasets[dataset] }
  })
}
