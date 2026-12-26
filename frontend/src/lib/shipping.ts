import { fetchJson, withTimeout } from './http.ts'
import type { ShippingPoint, ShippingResponse } from '../../shared/types/shipping.ts'
import type { TimePoint } from '../../shared/types/data.ts'

export async function shippingHistory(region: string, days = 365, signal?: AbortSignal): Promise<ShippingResponse> {
  return fetchJson(`/api/energy/shipping?region=${encodeURIComponent(region)}&days=${days}`, {
    cache: 'no-store', signal: withTimeout(30_000, signal),
    failure: 'Shipping history could not be loaded'
  })
}

export const shippingMetrics = [
  { key: 'daily_tanker_count', title: 'Daily tanker count', unit: 'observed vessel identities', product: 'ais_presence' },
  { key: 'port_visits', title: 'Port visits · confidence 4', unit: 'events', product: 'port_visits' },
  { key: 'loitering_events', title: 'Loitering events', unit: 'events', product: 'loitering' },
  { key: 'ais_gaps', title: 'AIS gaps · prototype', unit: 'events', product: 'ais_gaps' },
  { key: 'encounters', title: 'Encounters · supported vessel pairs', unit: 'events', product: 'encounters' }
] as const

export function shippingGroups(points: ShippingPoint[], metric: string): Map<string, ShippingPoint[]> {
  const groups = new Map<string, ShippingPoint[]>()
  for (const point of points) {
    if (point.metric !== metric) continue
    const key = `${point.region_sha256}/${point.dataset}/${point.methodology_id}`
    const rows = groups.get(key) ?? []
    rows.push(point)
    groups.set(key, rows)
  }
  return groups
}

export function shippingChart(rows: ShippingPoint[]): TimePoint[] {
  if (!rows.length) return []
  const byDate = new Map(rows.filter(row => row.query_complete).map(row => [row.date, row]))
  const dates = rows.map(row => row.date).sort()
  const result: TimePoint[] = []
  const day = 86_400_000
  const valueAt = (at: number) => {
    const value = byDate.get(new Date(at).toISOString().slice(0, 10))?.value
    return typeof value === 'number' && Number.isFinite(value) ? value : null
  }
  const comparisonAt = (at: number) => byDate.get(new Date(at).toISOString().slice(0, 10))?.is_lower_bound ? null : valueAt(at)
  const average = (at: number, days: number) => {
    let total = 0
    for (let offset = 0; offset < days; offset++) {
      const value = comparisonAt(at - offset * day)
      if (value === null) return null
      total += value
    }
    return total / days
  }
  for (let at = Date.parse(dates[0]); at <= Date.parse(dates.at(-1)!); at += day) {
    const date = new Date(at).toISOString().slice(0, 10)
    const value = valueAt(at)
    const priorDate = `${Number(date.slice(0, 4)) - 1}${date.slice(4)}`
    const priorAt = Date.parse(priorDate)
    const prior = !rows[0].dataset.endsWith(':latest') && new Date(priorAt).toISOString().slice(0, 10) === priorDate ? comparisonAt(priorAt) : null
    result.push({ date, value, avg7: average(at, 7), avg30: average(at, 30), prior,
      yoy: comparisonAt(at) !== null && value !== null && prior !== null && prior > 0 ? 100 * (value / prior - 1) : null,
      unknown: byDate.get(date)?.unknown_vessel_count ?? null })
  }
  return result
}
