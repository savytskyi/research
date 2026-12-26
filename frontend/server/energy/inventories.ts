import type { Inventories } from '../../shared/types/inventories'
import { freshness } from '../../shared/lib/energyIntegrity.ts'
import { energyDb } from './energyDb.ts'
import { energyCountries } from './energy.ts'
import { loadReleaseCalendars } from '../operations/dataSources.ts'
import { NotPublishedError } from '../infra/notPublished.ts'

/** Regional inventory index of the published energy generation (energy/catalog.py inventory_view, energy/serve.py). */
export async function loadInventories(root: string, country: string | null, region: string | null = null, signal?: AbortSignal): Promise<Inventories> {
  const countries = await energyCountries()
  const requested = country?.toUpperCase()
  const code = requested ? countries.find(c => c.iso2 === requested || c.iso3 === requested)?.iso2 : null
  if (requested && !code) throw new Error('Unknown inventory country')
  let snapshot: Inventories
  try {
    snapshot = await energyDb(root).request<Inventories>('inventory', {}, signal)
  }
  catch (error) {
    if (error instanceof NotPublishedError) throw new NotPublishedError('Inventory views have not been published yet: energy/sync.py ' +
      'prepares them with the energy catalog (a generation in fundamentals.duckdb).')
    throw error
  }
  // Filtering a request must never mutate the worker client's shared result.
  const data = { ...snapshot }
  if (data.schema_version !== 1 || !Array.isArray(data.series) || !Array.isArray(data.regions)) throw new Error('Unsupported inventory index')
  const selectedRegion = region ? data.regions.find(r => r.name === region) : null
  if (region && !selectedRegion) throw new Error('Unknown inventory region')
  if (code) data.series = data.series.filter(s => s.country === code)
  else if (selectedRegion) {
    const ids = new Set(selectedRegion.series_ids)
    data.series = data.series.filter(s => ids.has(s.id))
  }
  // Membership is needed only for the returned rows. Avoid sending thousands
  // of unrelated European series identifiers with each hub/country request.
  const visibleIds = new Set(data.series.map(s => s.id))
  data.regions = data.regions.map(r => ({ ...r, series_ids: r.series_ids.filter(id => visibleIds.has(id)) }))
  const calendars = await loadReleaseCalendars(root), now = Date.now()
  data.series = data.series.map(s => ({ ...s, ...freshness(s, now, calendars) }))
  return data
}
