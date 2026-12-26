import { readCheckedFile } from '../storage/checkedFile.ts'
import { readFile } from 'node:fs/promises'
import { resolve, sep } from 'node:path'
import type { ShippingCoverage, ShippingObservation, ShippingPoint, ShippingRegion, ShippingResponse } from '../../shared/types/shipping.ts'

type Manifest = {
  schema_version: number; computed_at: string; regions: ShippingRegion[]
  config: { history_start: string }; scopes: Record<string, ShippingResponse['scopes'][number]>
  files: Record<string, { path: string; sha256: string }>
  frontend?: Record<string, { path: string; sha256: string }>
}
const cache = new Map<string, { digest: string; value: unknown }>()

export async function loadShipping(root: string, regionId: string, days = 365): Promise<ShippingResponse> {
  const config = JSON.parse(await readFile(resolve(root, 'config/gfw_shipping.json'), 'utf8'))
  const regionConfig = JSON.parse(await readFile(resolve(root, 'config/gfw_shipping_regions.json'), 'utf8'))
  let health: Record<string, string> = {}
  try {
    health = JSON.parse(await readFile(resolve(root, 'state/gfw_shipping_health.json'), 'utf8'))
  } catch { /* no collection yet */ }
  const regions: ShippingRegion[] = regionConfig.regions
  if (!regions.some(region => region.id === regionId)) throw new Error('Shipping region not found')
  const products = Object.entries(config.products as Record<string, {
    delay_hours: number;
    available_start?: string;
    availability_status?: string;
    availability_note?: string
  }>).map(([product, settings]) => {
    const start = [config.history_start, settings.available_start || config.history_start].sort().at(-1)!
    const end = new Date(Date.now() - settings.delay_hours * 3_600_000).toISOString().slice(0, 10)
    return {
      product,
      status: 'unavailable',
      target_start: start,
      target_end: end,
      progress_percent: 0,
      covered_days: 0,
      target_days: Math.max(0, Math.round((Date.parse(end) - Date.parse(start)) / 86_400_000)),
      target_complete: false,
      earliest_observation: null,
      latest_observation: null,
      last_success_at: null,
      missing_periods: start < end ? [{ start, end }] : [],
      detail: 'No completed local queries',
      availability: {
        available_start: settings.available_start || null,
        availability_status: settings.availability_status || 'unknown',
        availability_note: settings.availability_note || ''
      }
    }
  })
  const unavailableCoverage: ShippingCoverage = { region_id: regionId, products, earliest_observation: null, latest_observation: null,
    last_success_at: null, observed_vessel_count: null, known_tanker_count: null, unknown_vessel_count: null,
    classification_fraction: null, source_latency_days: null, freshness: 'unknown', freshness_threshold_days: 7,
    limitations: 'No completed local coverage. Missing observations and classifications do not establish zero activity.' }
  const empty: ShippingResponse = { regions, health, points: [], observations: [], observation_count: 0,
    scopes: [], coverage: unavailableCoverage, loaded_at: new Date().toISOString(), computed_at: null, history_target: config.history_start, error: null }
  try {
    const manifest: Manifest = JSON.parse(await readFile(resolve(root, 'data/clean/gfw_shipping/current.json'), 'utf8'))
    if (manifest.schema_version !== 1) throw new Error('Unsupported shipping snapshot')
    async function table<T>(name: string, prepared = false): Promise<T> {
      const entry = prepared ? manifest.frontend?.[name] : manifest.files[name]
      if (!entry) throw new Error('Incomplete shipping snapshot')
      const path = resolve(root, entry.path)
      if (!path.startsWith(resolve(root, 'data/clean/gfw_shipping/versions') + sep)) throw new Error('Invalid shipping snapshot path')
      const previous = cache.get(path)
      if (previous?.digest === entry.sha256) return previous.value as T
      const content = await readCheckedFile(path, entry.sha256, 'Shipping snapshot integrity check failed')
      const value = JSON.parse(content.toString('utf8'))
      if ((!prepared && !Array.isArray(value)) || (prepared && (!value || typeof value !== 'object' || !Array.isArray(value.points) || !Array.isArray(value.observations)))) throw new Error('Invalid shipping table')
      if (cache.size >= 6) cache.clear()
      cache.set(path, { digest: entry.sha256, value })
      return value as T
    }
    if (manifest.frontend?.[regionId]) {
      const shard = await table<{
        points: ShippingPoint[];
        observations: ShippingObservation[];
        observation_count: number;
        coverage: ShippingCoverage
      }>(
        regionId,
        true
      )
      const coverage = structuredClone(shard.coverage)
      if (coverage.latest_observation) {
        const age = Math.floor((Date.now() - Date.parse(coverage.latest_observation)) / 86_400_000)
        coverage.source_latency_days = age
        coverage.freshness = age > coverage.freshness_threshold_days ? 'stale' : 'current'
      }
      let failures: Record<string, { region_id: string; product: string; detail: string; checked_at?: string }> = {}
      try {
        failures = JSON.parse(await readFile(resolve(root, 'state/gfw_shipping_failures.json'), 'utf8'))
      } catch { /* no failed scopes */ }
      for (const failure of Object.values(failures)) {
        const product = coverage.products.find(p => p.product === failure.product)
        if (failure.region_id === regionId && product && (!failure.checked_at || !product.last_success_at || failure.checked_at > product.last_success_at)) {
          product.status = 'failed'
          product.detail = failure.detail
        }
      }
      const latest = shard.points.map(p => p.date).sort().at(-1)
      const cutoff = latest && Number.isFinite(days) && days > 0 ? Date.parse(latest) - (Math.min(days, 6000) + 366) * 86_400_000 : -Infinity
      return { ...empty, computed_at: manifest.computed_at, history_target: manifest.config.history_start,
        points: shard.points.filter(p => Date.parse(p.date) >= cutoff), observations: shard.observations,
        observation_count: shard.observation_count, coverage,
        scopes: Object.values(manifest.scopes).filter(scope => scope.region_id === regionId) }
    }
    const [points, revisions] = await Promise.all([table<ShippingPoint[]>('daily'), table<ShippingObservation[]>('revisions')])
    const latest = new Map<string, ShippingObservation>()
    for (const row of revisions) if (row.region_id === regionId) latest.set(
      `${row.record_id}/${row.dataset}/${(row as ShippingObservation & { methodology_id?: string }).methodology_id || ''}`,
      row
    )
    const geographyHashes = new Set(points.filter(point => point.region_id === regionId).map(point => point.region_sha256))
    const observations = [...latest.values()].filter(row => geographyHashes.has(row.region_sha256))
      .sort((a, b) => b.timestamp.localeCompare(a.timestamp))
    // Raw payloads and identity receipts stay server-side; send normalized fields.
    const visible = observations.slice(0, 250).map(row => {
      const { record_id, revision_id, source_record_id, canonical_event_id, region_id, region_name, region_sha256,
        product, event_type, timestamp, end_timestamp, latitude, longitude, vessel_type, vessels,
        confidence, port_id, port_name, port_country, country, dataset, source_url, retrieved_at, location_method } = row
      return { record_id, revision_id, source_record_id, canonical_event_id, region_id, region_name, region_sha256,
        product, event_type, timestamp, end_timestamp, latitude, longitude, vessel_type, vessels,
        confidence, port_id, port_name, port_country, country, dataset, source_url, retrieved_at, location_method }
    })
    return { ...empty, computed_at: manifest.computed_at, history_target: manifest.config.history_start,
      points: points.filter(point => point.region_id === regionId), observations: visible,
      observation_count: observations.length,
      scopes: Object.values(manifest.scopes).filter(scope => scope.region_id === regionId) }
  } catch (error) {
    const message = error instanceof Error ? error.message : 'Shipping data unavailable'
    return { ...empty, error: message.includes('ENOENT') ? 'No regional history collected yet. Missing data do not mean zero activity.' : message }
  }
}
