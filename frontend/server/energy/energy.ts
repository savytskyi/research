import { checkoutRoot } from '../checkoutRoot.ts'
import { createReadCache } from '../../shared/lib/readCache.ts'
import { assessFeed } from '../../shared/lib/sourceHealth.ts'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import type { EnergyCatalog, EnergyHistory, EnergySeries, SourceHealth } from '../../shared/types/energy.ts'
import { energyDb, EnergyNotFound } from './energyDb.ts'
import { HttpRequestError } from '../infra/httpRequest.ts'
import { NotPublishedError } from '../infra/notPublished.ts'

import { freshness } from '../../shared/lib/energyIntegrity.ts'
import { loadReleaseCalendars } from '../operations/dataSources.ts'
import { qualityOverview } from '../../shared/lib/dataQuality.ts'

type RunLogRow = Record<string, string>
export type RunLogReader = (root: string, sources: string[]) => Promise<RunLogRow[]>

/** Collector run-log rows (system.sqlite), read by the persistent storage worker (energy/serve.py op run_log) instead
 *  of one `python -m backend.storage run-log` process per request; [] before the database exists. */
export const readRunLog: RunLogReader = async (root, sources) => {
  const rows = await energyDb(root).request<Record<string, unknown>[]>('run_log', { sources })
  return rows.map(row => Object.fromEntries(Object.entries(row).map(([key, value]) => [key, value == null ? '' : String(value)])))
}
export { freshness } from '../../shared/lib/energyIntegrity.ts'

// The published catalog is a generation in fundamentals.duckdb (energy/generation.py), read through the energy
// worker (energy/serve.py, ./energyDb.ts). Results are cached per generation: a new publication is picked up by the
// next request, and one request never mixes two generations.
type Generation = { generation: number; published_at: string | null }
const catalogs = new Map<string, { generation: number; value: EnergyCatalog }>()

/** The country registry of this code checkout (config/countries.json; energy/countries.py reads the same file). */
let countryList: EnergyCatalog['countries'] | null = null
export async function energyCountries(): Promise<EnergyCatalog['countries']> {
  countryList ??= (JSON.parse(await readFile(
    resolve(checkoutRoot, 'config/countries.json'),
    'utf8'
  )) as { countries: EnergyCatalog['countries'] }).countries
  return countryList
}

async function emptyCatalog(_root: string): Promise<EnergyCatalog> {
  return { schema_version: 1, published_at: null, countries: await energyCountries(), series: [], sync_runs: [] }
}

const pendingCatalogs = createReadCache<EnergyCatalog>({ ttlMs: 0, maxEntries: 0 })

async function loadPublishedCatalog(root: string, signal: AbortSignal) {
  try {
    const { generation } = await energyDb(root).request<Generation>('generation', {}, signal)
    const cached = catalogs.get(root)
    if (cached?.generation === generation) return cached.value
    const value = await energyDb(root).request<EnergyCatalog>('catalog', { generation }, signal)
    if (value.schema_version !== 1) throw new Error('Unsupported energy catalog version')
    if (catalogs.size >= 4) catalogs.clear()
    catalogs.set(root, { generation, value })
    return value
  } catch (error) {
    if (!(error instanceof NotPublishedError)) throw error
    return emptyCatalog(root)
  }
}

export async function energyCatalog(root: string, assessFreshness = true, signal?: AbortSignal): Promise<EnergyCatalog> {
  const result = await pendingCatalogs(root, shared => loadPublishedCatalog(root, shared), signal)
  if (!assessFreshness) return result
  const calendars = await loadReleaseCalendars(root), now = Date.now()
  return { ...result, series: result.series.map(item => freshness(item, now, calendars)) }
}

export async function energyTradeCountry(root: string, country: string, period?: string, signal?: AbortSignal): Promise<EnergySeries[]> {
  if (!/^[A-Z]{2}$/.test(country)) throw new HttpRequestError('Invalid country', 400)
  if (period && !/^\d{4}-(0[1-9]|1[0-2])-01$/.test(period)) throw new HttpRequestError('Invalid trade period', 400)
  let series: EnergySeries[]
  try {
    series = await energyDb(root).request<EnergySeries[]>('trade', { country, period: period || null }, signal)
  }
  catch (error) {
    if (error instanceof NotPublishedError) return []
    throw error
  }
  const calendars = await loadReleaseCalendars(root), now = Date.now()
  return series.map(s => freshness(s, now, calendars))
}

export async function energyHistory(root: string, id: string, compact = false, signal?: AbortSignal): Promise<EnergyHistory> {
  if (!/^[a-f0-9]{32}$/.test(id)) throw new HttpRequestError('Energy series not found', 404)
  let answer: { payload: EnergyHistory; item: EnergySeries }
  try {
    answer = await energyDb(root).request('history', { id, compact }, signal)
  }
  catch (error) {
    if (error instanceof EnergyNotFound) throw new HttpRequestError('Energy series not found', 404, { cause: error })
    throw error
  }
  // energy/catalog.py rebuilt the history from observations at the generation's cutoff and verified its fingerprint.
  const { payload, item } = answer
  if (payload.meta?.id !== item.id || item.id !== id || !Array.isArray(payload.points) || !Array.isArray(payload.warnings)) {
    throw new Error('Energy history does not match its catalog entry')
  }
  return { ...payload, meta: freshness(item, Date.now(), await loadReleaseCalendars(root)) }
}

/** Sync fields of legacy prepared objects; generations carry them on every row (kept for saved snapshots). */
export type SyncStates = { by_dataset:Record<string, Partial<EnergySeries>>; by_series:Record<string, Partial<EnergySeries>> }
export function withSync<T extends { id:string; source:string; dataset?:string }>(row:T, sync?:SyncStates): T {
  const state = sync?.by_series[row.id] ?? sync?.by_dataset[`${row.source}\t${row.dataset}`]
  return state ? { ...row, ...state } : row
}

type PreparedView = {
  generation:number; published_at:string | null; countries:EnergyCatalog['countries']; sync_runs:EnergyCatalog['sync_runs'];
  source_health:EnergyCatalog['source_health']; series:EnergySeries[]; country_sections:Record<string, string[]> | null;
  available_countries:string[]; country_counts?:Record<string, number>; trade_countries?:string[];
  source_summaries?:NonNullable<EnergyCatalog['source_summaries']>
}

/** Complete research catalog remains available; browser pages request prepared slices. */
export async function energyBrowserCatalog(root: string, countryCode?: string, view?: string, signal?: AbortSignal): Promise<EnergyCatalog> {
  if (view) {
    const mapping = await emptyCatalog(root)
    const country = countryCode ? mapping.countries.find(c => c.iso2 === countryCode.toUpperCase() || c.iso3 === countryCode.toUpperCase()) : null
    if (countryCode && !country) throw new HttpRequestError('Country not found', 404)
    let index: PreparedView
    try {
      index = await energyDb(root).request<PreparedView>('view', { view, country: country?.iso2 ?? null }, signal)
    }
    catch (error) {
      if (error instanceof EnergyNotFound) throw new HttpRequestError('Prepared Energy view not found', 404, { cause: error })
      if (error instanceof NotPublishedError) return mapping
      throw error
    }
    const calendars = await loadReleaseCalendars(root), now = Date.now()
    const source_summaries = view === 'data-sources' ? Object.fromEntries(Object.entries(index.source_summaries || {}).map(([name, summary]) => {
      const assessed = (summary.freshness_inputs || []).map(input => freshness(
        {
          source:name,
          source_series_id:input.source_series_id,
          frequency:input.frequency,
          stale_after_days:input.stale_after_days,
          summary:input.latest_date ? { latest_date:input.latest_date } : null
        } as EnergySeries,
        now,
        calendars
      ).freshness_status)
      const { freshness_inputs: _freshness, ...publicSummary } = summary
      return [name, { ...publicSummary, stale_series:assessed.filter(s => s === 'stale').length, missing_series:assessed.filter(s => s === 'missing').length }]
    })) : undefined
    const sources = new Set(index.series.map(s => s.source))
    if (view === 'macro') {
      sources.add('World Bank')
      sources.add('FRED')
    }
    if (view === 'long-term') sources.add('Energy Institute')
    if (view === 'trade') sources.add('UN Comtrade')
    if (view === 'gas-lng' || [...sources].some(s => s.startsWith('GIE '))) sources.add('GIE')
    const sync_runs = view === 'data-sources' ? index.sync_runs : index.sync_runs.filter(run => sources.has(run.source))
    return { schema_version:1, published_at:index.published_at, countries:index.countries, sync_runs,
      source_health:index.source_health,
      // Only the reporter list is used by pages (EnergyTrade); their rows come from /api/energy/trade/<country>.
      trade_shards:view === 'trade' ? Object.fromEntries((index.trade_countries || []).map(code => [code, { generation:index.generation }])) : undefined,
      country_counts:view === 'countries' ? index.country_counts : undefined,
      country_sections:index.country_sections ?? undefined,
      available_countries:index.available_countries, source_summaries,
      series:index.series.map(item => freshness(item, now, calendars)) }
  }
  const catalog = await energyCatalog(root, true, signal)
  const country = countryCode ? catalog.countries.find(c => c.iso2 === countryCode.toUpperCase() || c.iso3 === countryCode.toUpperCase()) : null
  if (countryCode && !country) throw new Error('Country not found')
  const selected = country ? catalog.series.filter(s => s.country === country.iso2 || (s.source === 'ENTSOG' && [
    s.origin_country,
    s.destination_country
  ].includes(country.iso2))) : catalog.series
  return { ...catalog, series:selected.map(item => {
    const { file:_file, sha256:_sha, ...series } = item
    const { native:_native, ...metadata } = series.metadata
    return { ...series, metadata }
  }) }
}

export async function energyComparison(root:string, id:string, signal?: AbortSignal): Promise<EnergySeries[]> {
  if (!/^[a-f0-9]{32}$/.test(id)) throw new HttpRequestError('Invalid comparison series', 400)
  let rows: EnergySeries[]
  try {
    rows = await energyDb(root).request<EnergySeries[]>('comparison', { id }, signal)
  }
  catch (error) {
    if (error instanceof EnergyNotFound || error instanceof NotPublishedError) return []
    throw error
  }
  const calendars = await loadReleaseCalendars(root), now = Date.now()
  return rows.map(s => freshness(s, now, calendars))
}

type OverviewGroup = {
  key: string;
  metric: string;
  source: string;
  product: string;
  frequency: string;
  unit: string;
  scope: string;
  count: number;
  periods: string[]
}
type OverviewIndex = { groups: OverviewGroup[]; countries: EnergyCatalog['countries']; sync_runs: EnergyCatalog['sync_runs']; published_at: string | null }

export async function energyOverviewIndex(root: string, signal?: AbortSignal): Promise<OverviewIndex> {
  try {
    return await energyDb(root).request<OverviewIndex>('overview_index', {}, signal)
  }
  catch (error) {
    if (!(error instanceof NotPublishedError)) throw error
    return { groups: [], countries: (await emptyCatalog(root)).countries, sync_runs: [], published_at: null }
  }
}

export async function energyOverviewCatalog(root: string, signal?: AbortSignal): Promise<EnergyCatalog> {
  const index = await energyOverviewIndex(root, signal)
  return {
    schema_version: 1,
    countries: index.countries || [],
    sync_runs: index.sync_runs || [],
    published_at: index.published_at || null,
    series: [],
    overview_groups: index.groups
  }
}

export async function energyOverviewRows(root: string, key: string, period: string, signal?: AbortSignal) {
  if (!/^[a-f0-9]{32}$/.test(key) || !/^\d{4}-\d{2}-\d{2}$/.test(period)) throw new HttpRequestError('Invalid overview selection', 400)
  try {
    return await energyDb(root).request<{ period: string; rows: Array<Record<string, unknown>> }>('overview_rows', { key, period }, signal)
  }
  catch (error) {
    if (error instanceof EnergyNotFound) throw new HttpRequestError('Overview cohort not found', 404, { cause: error })
    throw error
  }
}

async function externalHealth(root: string, signal?: AbortSignal): Promise<Record<string, SourceHealth> | undefined> {
  try {
    return await energyDb(root).request<Record<string, SourceHealth>>('external_health', {}, signal)
  }
  catch (error) {
    if (error instanceof NotPublishedError) return undefined
    throw error
  }
}

export async function energySourceHealth(root: string, signal?: AbortSignal) {
  const files: Record<string,string> = {
    'Global Fishing Watch': 'gfw_shipping_health.json',
    'GFW vessel activity':'gfw_health.json',
    'IMF PortWatch':'portwatch_health.json',
    'IMF PortWatch (ports, chokepoints, disruptions)':'portwatch_global_health.json',
    Copernicus:'copernicus_health.json',
    Aramco:'aramco_health.json',
  }
  // Independent reads (energy worker, run log): concurrently.
  const runLog = readRunLog(root, ['GACC / China Customs', 'Mysteel / Longzhong']).then(rows => ({ rows }), (error: unknown) => ({ error }))
  const prepared = { external_health: await externalHealth(root, signal) }
  const result: Record<string, SourceHealth> = Object.fromEntries(await Promise.all(Object.entries(files).map(async ([source,file]) => {
    try {
      const raw = JSON.parse(await readFile(resolve(root,'state',file),'utf8'))
      return [
        source,
        {
          ...prepared?.external_health?.[source],
          status:prepared?.external_health?.[source]?.status === 'error' ? 'error' : raw.poll_status || 'unknown',
          detail:prepared?.external_health?.[source]?.status === 'error' ? prepared.external_health[source].detail : raw.detail || prepared?.external_health?.[source]?.detail || '',
          last_success:raw.last_success_at || null,
          latest_observation:prepared?.external_health?.[source] ? prepared.external_health[source].latest_observation : raw.latest_observation_at || null,
          records:prepared?.external_health?.[source]?.records ?? null
        }
      ]
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
      return [
        source,
        {
          ...prepared?.external_health?.[source],
          status:'unknown',
          detail:'No collector health snapshot',
          latest_observation:prepared?.external_health?.[source]?.latest_observation || null,
          last_success:null,
          records:prepared?.external_health?.[source]?.records ?? null
        }
      ]
    }
  })))
  try {
    // The collector run log is table run_log in system.sqlite (formerly logs/sync_runs.csv).
    const read = await runLog
    if ('error' in read) throw read.error
    const rows = read.rows
    for (const [source, original, dataset, frequency] of [
      [
        'GACC',
        'GACC / China Customs',
        'china_petroleum_trade_monthly',
        'monthly'
      ],
      [
        'Mysteel',
        'Mysteel / Longzhong',
        'china_products_weekly',
        'weekly'
      ]
    ]) {
      const runs = rows.filter(r => r.source === original && r.dataset === dataset)
      const latest = runs.at(-1)
      const success = runs.filter(r => r.status === 'ok').at(-1)
      if (latest) result[source] = {
        status:latest.status,
        detail:latest.note || '',
        latest_observation:null,
        last_success:success?.synced_at_utc || null,
        frequency,
        records:null
      }
    }
  } catch (error) {
    console.warn(`run log unavailable: ${error instanceof Error ? error.message : String(error)}`)
  }
  return Object.fromEntries(Object.entries(result).map(([source,row]) => [source, assessFeed(row)]))
}

/** Dataset health: freshness/delay classes, failed syncs, validation findings and coverage. */
export async function energyQuality(root: string, signal?: AbortSignal) {
  return qualityOverview(await energyCatalog(root, true, signal))
}
