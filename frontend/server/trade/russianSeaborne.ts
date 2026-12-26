import { readCheckedFile } from '../storage/checkedFile.ts'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'

export async function loadRussianSeaborne(root: string, now = new Date()) {
  let manifest
  try {
    manifest = JSON.parse(await readFile(resolve(root, 'data/derived/russian_seaborne/current.json'), 'utf8'))
  }
  catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return {
      status: 'unavailable',
      detail: 'No Russian seaborne generation prepared. Missing data does not mean zero activity.'
    }
    throw error
  }
  if (manifest.schema_version !== 1 || manifest.source !== 'russian_seaborne' || !/^[a-f0-9]{64}$/.test(manifest.revision)
      || manifest.sha256 !== manifest.revision || manifest.file !== `data/derived/russian_seaborne/versions/${manifest.revision}.json`) throw new Error('Invalid Russian seaborne manifest')
  const raw = await readCheckedFile(resolve(root, manifest.file), manifest.sha256, 'Russian seaborne checksum mismatch')
  const data = JSON.parse(raw.toString('utf8'))
  if (data.schema_version !== 1 || data.source !== 'russian_seaborne') throw new Error('Invalid Russian seaborne generation')
  // The complete histories remain in the immutable local generation. Bound UI
  // payloads by region, not by global slicing that could hide one terminal.
  data.ais.events = data.ais.regions.flatMap((region: { id: string }) => data.ais.events.filter((e: { region_id: string }) => e.region_id === region.id).slice(-100))
  data.ais.daily = data.ais.regions.flatMap((region: { id: string }) => data.ais.daily.filter((e: { region_id: string }) => e.region_id === region.id).slice(-365))
  data.portwatch.daily = data.ais.regions.flatMap((region: { id: string }) => data.portwatch.daily.filter((e: { region_id: string }) => e.region_id === region.id).slice(-730))
  data.customs.series = data.customs.series.map((series: { rows: { period: string }[] }) => {
    const last = series.rows.map(row => row.period).sort().at(-1)
    return { ...series, rows: series.rows.filter(row => row.period === last) }
  })
  // Source ages must advance even when synchronization stops. Retain the
  // original preparation/retrieval timestamps, and calculate presentation age.
  const ageSeconds = (at: string | null | undefined) => {
    const parsed = at ? Date.parse(at) : NaN
    return Number.isFinite(parsed) ? Math.max(0, (now.getTime() - parsed) / 1000) : null
  }
  for (const region of data.gfw?.regions || []) {
    const age = ageSeconds(region.latest_observation ? region.latest_observation + 'T00:00:00Z' : null)
    region.freshness = age == null ? 'unknown' : Math.floor(age / 86400) > region.freshness_threshold_days ? 'stale' : 'current'
  }
  if (data.norwegian_transit) {
    const age = ageSeconds(data.norwegian_transit.latest_observation)
    data.norwegian_transit.freshness = age == null ? "no_observations" : age > 3600 ? "stale" : "recent_reception"
  }
  for (const region of data.ais.regions) {
    const age = ageSeconds(region.latest_observation)
    region.freshness_age_hours = age == null ? null : Math.round(age / 36) / 100
    region.freshness = age == null ? 'no_observations' : age > (region.freshness_threshold_seconds || 900) ? 'stale' : 'recent_reception'
  }
  for (const point of data.portwatch.daily) {
    const age = ageSeconds(point.date + 'T00:00:00Z')
    point.source_age_days = age == null ? null : Math.floor(age / 86400)
    point.freshness = age == null ? 'unknown' : Math.floor(age / 86400) > 14 ? 'stale' : 'within_14_day_threshold'
  }
  for (const coverage of Object.values(data.ais.sanctions?.coverage || {}) as { status: string; fetched_at?: string }[]) {
    const age = ageSeconds(coverage.fetched_at)
    if (age != null && ['available', 'stale'].includes(coverage.status)) coverage.status = age > 7 * 86400 ? 'stale' : 'available'
  }
  for (const match of data.ais.sanctions?.matches || []) {
    match.stale = data.ais.sanctions.coverage[match.authority]?.status === 'stale'
  }
  return { ...data, status: 'available', served_at: now.toISOString(), revision: manifest.revision }
}
