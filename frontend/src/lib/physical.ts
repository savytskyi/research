import type { InfrastructureStatus, PhysicalRow } from '../../shared/types/physical.ts'
import type { TimePoint } from '../../shared/types/data.ts'
export function physicalNumber(value: unknown): number | null {
  if (value == null || String(value).trim() === '') return null
  const number = Number(value)
  return Number.isFinite(number) ? number : null
}
export function dataAge(date: string | undefined, now = Date.now()): number | null {
  if (!date) return null
  const parsed = Date.parse(date)
  return Number.isFinite(parsed) && parsed <= now ? (now - parsed) / 86400000 : null
}
export function freshness(date: string | undefined, threshold: number, now = Date.now()) {
  const age = dataAge(date, now)
  if (age == null) return 'unavailable'
  // Daily collector series use UTC calendar days; instantaneous scenes use elapsed time.
  const comparableAge = date && /^\d{4}-\d{2}-\d{2}$/.test(date)
    ? Math.floor(now / 86400000) - Date.parse(date) / 86400000 : age
  return comparableAge > threshold ? 'stale' : 'observed'
}
export function safeSourceUrl(value?: string) {
  if (!value) return null
  try {
    const url = new URL(value)
    return ['http:', 'https:'].includes(url.protocol) ? url.href : null
  } catch {
    return null
  }
}
// Add calendar gaps as nulls: missing days must not become zeros or connected lines.
export function dailyPoints(rows: PhysicalRow[], fields: Record<string, string>): TimePoint[] {
  const points = new Map<string, TimePoint>()
  for (const row of rows) {
    const date = row.date || row.observation_date
    if (!/^\d{4}-\d{2}-\d{2}$/.test(date) || !Number.isFinite(Date.parse(date)) || new Date(date).toISOString().slice(0, 10) !== date) continue
    points.set(date, { date, ...Object.fromEntries(Object.entries(fields).map(([key, column]) => [key, physicalNumber(row[column])])) })
  }
  const dates = [...points.keys()].sort()
  if (!dates.length) return []
  const result: TimePoint[] = []
  const cursor = new Date(dates[0] + 'T00:00:00Z')
  while (cursor.toISOString().slice(0, 10) <= dates.at(-1)!) {
    const date = cursor.toISOString().slice(0, 10)
    result.push(points.get(date) ?? { date, ...Object.fromEntries(Object.keys(fields).map(k => [k, null])) })
    cursor.setUTCDate(cursor.getUTCDate() + 1)
  }
  return result
}
export function tankerGroups(rows: PhysicalRow[]) {
  // A changed polygon is a different series, even when the zone name is unchanged.
  return [...new Set(rows.map(r => r.zone_sha256))].map(hash => {
    const days = new Map<string, PhysicalRow>()
    for (const row of rows.filter(r => r.zone_sha256 === hash)) {
      const day = days.get(row.observation_date) ?? { date: row.observation_date }
      day[row.metric] = row.value
      days.set(row.observation_date, day)
    }
    return {
      hash,
      rows: rows.filter(r => r.zone_sha256 === hash),
      points: dailyPoints(
        [...days.values()],
        {
          arrivals: 'tanker_arrivals',
          departures: 'tanker_departures'
        }
      )
    }
  })
}

export function observationTime(row?: PhysicalRow) {
  return row?.observed_at || row?.observation_at || row?.acquisition_at || row?.observation_date || row?.date || ''
}
export function observationAgeReference(row?: PhysicalRow) {
  // Preserve day precision for calendar-day freshness, including GFW daily aggregates.
  return row?.time_precision === 'day' ? row.observation_date || row.date || '' : row?.age_reference_at || observationTime(row)
}
export function tankerObservations(rows: PhysicalRow[]) {
  return rows.filter(row => row.vessel_type === 'tanker' && ['port_visits', 'ais_presence'].includes(row.product))
}
export function hasNumericSeries(points: TimePoint[], keys: string[]) {
  return points.some(point => keys.some(key => typeof point[key] === 'number' && Number.isFinite(point[key])))
}
export function inferenceStaleReasons(status: InfrastructureStatus, now: number) {
  const reasons: string[] = []
  const days = status.rule_parameters.freshness_days
  if (freshness(status.as_of_at, days, now) === 'stale') reasons.push('Inference snapshot is stale')
  if (freshness(status.latest_observation_at, days, now) === 'stale') reasons.push('Latest inference observation is stale')
  const refs = new Set([...status.supporting_evidence, ...status.conflicting_evidence])
  const physicalWindows: { dates: Set<string>; minimum: number }[] = []
  for (const [name, signal] of [['PortWatch', status.port_signal], ['GFW', status.tanker_signal]] as const) {
    if (!signal.evidence?.some(ref => refs.has(ref))) continue
    if (freshness(signal.latest_date, days, now) === 'stale') {
      reasons.push(`${name} decision input is stale`)
    } else if (Array.isArray(signal.current_dates) && typeof signal.minimum_comparable_days === 'number') {
      const freshDays = new Set(signal.current_dates.filter((date): date is string =>
        typeof date === 'string' && freshness(date, days, now) === 'observed'))
      physicalWindows.push({ dates: freshDays, minimum: signal.minimum_comparable_days })
      if (freshDays.size < signal.minimum_comparable_days) reasons.push(`${name} decision window no longer has enough fresh days`)
    }
  }
  if (physicalWindows.length === 2 && physicalWindows.every(window => window.dates.size >= window.minimum)) {
    const [port, tanker] = physicalWindows
    const shared = [...port.dates].filter(date => tanker.dates.has(date)).length
    if (shared < Math.max(port.minimum, tanker.minimum)) reasons.push('Physical decision windows no longer share enough fresh days')
  }
  if (status.official_signal.evidence?.some(ref => refs.has(ref)) && freshness(
    status.official_status_date,
    status.rule_parameters.official_freshness_days,
    now
  ) === 'stale') reasons.push('Official decision input is stale')
  return reasons
}
