import { createReadCache } from '../../shared/lib/readCache.ts'
// Readers for the original catalog and dataset routes, including their published-file compatibility.
import { createHash } from 'node:crypto'
import { access, readFile, stat } from 'node:fs/promises'
import { resolve } from 'node:path'
import { checkoutRoot } from '../checkoutRoot.ts'
import { homedir } from 'node:os'
import Papa from 'papaparse'
import { inventorySnapshotMatches } from '../../shared/lib/inventorySnapshot.ts'
import { datasetStamp, listNavigationDatasets, readDatasetTextOrNull, selectDataset } from '../storage/datasets.ts'
import { jodiCoverage, monthIndex } from '../energy/jodiCoverage.ts'
import type { TimePoint } from '../../shared/types/data.ts'
import { cotWeeklyChange, cotWeek, finalCot, reportChange } from '../../shared/lib/cotChanges.ts'
import { zScore } from '../../shared/lib/stats.ts'
import { publishedGasStorage } from '../energy/gasStorage.ts'
import { HttpRequestError } from '../infra/httpRequest.ts'

const runtimeRoot = process.env.SR_RUNTIME_ROOT
const repoRoot = runtimeRoot ? resolve(runtimeRoot === '~' ? homedir() : runtimeRoot.replace(/^~\//, () => homedir() + '/')) : checkoutRoot
const dataRoot = resolve(repoRoot, 'data')
const configRoot = resolve(repoRoot, 'config')
const MAX_RESPONSE_CACHE = 256
const MAX_PARSED_DATASETS = 128

function putBounded<K, V>(map: Map<K, V>, key: K, value: V, limit: number) {
  map.delete(key)
  map.set(key, value)
  if (map.size > limit) map.delete(map.keys().next().value!)
}

const responseCache = new Map<string, { mtimeMs: number; value: unknown }>()
// Computed responses keyed by the dataset's database commit marker.
const datasetResponseCache = new Map<string, { stamp: string; value: unknown }>()

type CsvRow = Record<string, string>

function numberOrNull(value: unknown): number | null {
  const parsed = Number(value)
  return (typeof value === 'string' && !value.trim()) || value == null || !Number.isFinite(parsed) ? null : parsed
}

async function exists(path: string) {
  try {
    await access(path)
    return true
  } catch {
    return false
  }
}

async function cached<T>(path: string, loader: () => Promise<T>): Promise<T> {
  const { mtimeMs } = await stat(path)
  const previous = responseCache.get(path)
  if (previous?.mtimeMs === mtimeMs) {
    putBounded(responseCache, path, previous, MAX_RESPONSE_CACHE)
    return previous.value as T
  }
  const value = await loader()
  putBounded(responseCache, path, { mtimeMs, value }, MAX_RESPONSE_CACHE)
  return value
}

function parseCsv(text: string, path: string): CsvRow[] {
  const parsed = Papa.parse<CsvRow>(text, { header: true, skipEmptyLines: true })
  if (parsed.errors.length) throw new Error(`Could not parse ${path}: ${parsed.errors[0]?.message}`)
  return parsed.data
}

const parsedDatasets = new Map<string, { text: string; rows: CsvRow[] }>()

/** Rows of a stored tabular dataset (server/datasets.ts), or null when it is not stored. Parsed rows are
 * reused while the dataset text is unchanged (the text itself is cached until its database commits). */
async function datasetCsvOrNull(path: string, signal?: AbortSignal): Promise<CsvRow[] | null> {
  const text = await readDatasetTextOrNull(repoRoot, path, signal)
  if (text == null) return null
  const previous = parsedDatasets.get(path)
  if (previous?.text === text) {
    putBounded(parsedDatasets, path, previous, MAX_PARSED_DATASETS)
    return previous.rows
  }
  const rows = parseCsv(text, path)
  putBounded(parsedDatasets, path, { text, rows }, MAX_PARSED_DATASETS)
  return rows
}

async function datasetCsv(path: string, signal?: AbortSignal): Promise<CsvRow[]> {
  const rows = await datasetCsvOrNull(path, signal)
  if (rows == null) throw new Error(`ENOENT: dataset not stored: ${path}`)
  return rows
}

async function json(path: string): Promise<Record<string, unknown>> {
  return cached(path, async () => JSON.parse(await readFile(path, 'utf8')))
}

function rollingZ(values: Array<number | null>, index: number, window = 156, minimum = 52) {
  const sample = values
    .slice(Math.max(0, index - window + 1), index + 1)
    .filter((value): value is number => value != null)
  return sample.length >= minimum ? zScore(values[index], sample) : null
}

async function fetchedAt(source: 'eia', id: string) {
  const path = resolve(dataRoot, 'raw', source, `${id}_latest.json`)
  if (!(await exists(path))) return null
  return (await json(path)).fetched_at_utc ?? null
}

function latestFirstSeen(rows: CsvRow[], valueColumn: string, revisionTracked = false) {
  for (let index = rows.length - 1; index >= 0; index -= 1) {
    const row = rows[index]
    if (numberOrNull(row[valueColumn]) != null) {
      return (revisionTracked ? row.revision_first_seen_at : row.first_seen_at) || null
    }
  }
  return null
}

export async function loadEia(id: string, signal?: AbortSignal) {
  const definition = (await json(resolve(configRoot, 'eia_series.json')))[id] as
    { frequency?: string; release_schedule?: 'eia_wngsr' | 'eia_930' } | undefined
  if (definition?.release_schedule === 'eia_wngsr') {
    const publication = await publishedGasStorage(repoRoot, id, undefined, signal)
    const series = publication.series[0]
    return {
      meta: {
        id,
        source: 'U.S. Energy Information Administration',
        sourceShort: 'EIA',
        sourceCode: series?.code ?? id,
        nativeDescription: series?.label ?? id,
        frequency: 'weekly',
        unit: 'Bcf',
        availableDate: null,
        checkedAt: series?.checked_at ?? null,
        releaseSchedule: 'eia_wngsr',
        availabilityQuality: 'Observations from the published Energy catalog.',
        generation: publication.generation,
        status: series?.status ?? 'unavailable',
        detail: series?.detail,
      },
      points: series?.points ?? [],
    }
  }
  const rows = await datasetCsvOrNull(resolve(dataRoot, 'clean', 'eia', `${id}.csv`), signal)
  if (rows == null) throw new Error(`EIA dataset not found: ${id}`)
  const first = rows[0] ?? {}
  return {
    meta: {
      id,
      source: 'U.S. Energy Information Administration',
      sourceShort: 'EIA',
      sourceCode: first.series || id,
      nativeDescription: first['series-description'] || id,
      frequency: definition?.frequency ?? 'weekly',
      unit: first.units || '',
      availableDate: latestFirstSeen(rows, 'value', true),
      checkedAt: await fetchedAt('eia', id),
      // Gas storage publishes Thursday (WNGSR), the petroleum series Wednesday (WPSR): config/eia_series.json says which.
      releaseSchedule: definition?.release_schedule === 'eia_930' ? null : definition?.release_schedule ?? 'eia_wpsr',
      availabilityQuality: 'Collector receipt for the current revision when known. Series values reflect the latest vintage.'
    },
    points: rows.map((row) => ({
      date: definition?.frequency === 'hourly' ? `${row.hour_ending_utc}:00:00Z` : row.period,
      value: numberOrNull(row.value)
    }))
  }
}

export async function loadChinaProducts(signal?: AbortSignal) {
  const path = resolve(dataRoot, 'clean', 'mysteel', 'china_products_weekly.csv')
  const statePath = resolve(repoRoot, 'state', 'mysteel_manifest.json')
  const state = await exists(statePath) ? await json(statePath) : null
  // Read the CSV bytes and derive its digest together: a sync may replace files
  // between requests. Never pair new levels with metrics from an older CSV.
  const content = await readDatasetTextOrNull(repoRoot, path, signal) ?? ''
  const parsed = Papa.parse<CsvRow>(content, { header: true, skipEmptyLines: true })
  if (content && parsed.errors.length) throw new Error('Could not parse Mysteel inventory CSV')
  const rows = content ? parsed.data : []
  const metricsPath = resolve(dataRoot, 'clean', 'mysteel', 'metrics.json')
  const metrics = await exists(metricsPath) ? await json(metricsPath) : null
  const consistent = inventorySnapshotMatches(metrics, createHash('sha256').update(content).digest('hex'))
  return {
    meta: {
      id: 'china_products_weekly', source: 'Mysteel / Longzhong (隆众资讯)',
      sourceShort: 'Mysteel / Longzhong', frequency: 'weekly', unit: 'metric_tonnes', releaseSchedule: 'mysteel_weekly',
      availableDate: rows.at(-1)?.published_at || null,
      availabilityQuality: 'Article publication timestamp (Asia/Shanghai); observation is the survey reference date'
    },
    status: rows.length && !consistent ? 'incomplete' : state?.status ?? 'not_synced', checkedAt: state?.checked_at ?? null,
    metrics: rows.length && consistent ? metrics : null,
    points: rows.map((row) => ({
      date: row.period, gasoline: numberOrNull(row.gasoline_inventory_tonnes),
      diesel: numberOrNull(row.diesel_inventory_tonnes), combined: numberOrNull(row.combined_inventory_tonnes),
      gasolineReportedWow: numberOrNull(row.gasoline_wow_pct), dieselReportedWow: numberOrNull(row.diesel_wow_pct),
      sourceUrl: row.source_url, publishedAt: row.published_at
    }))
  }
}

export async function loadChinaTrade(signal?: AbortSignal) {
  const directory = resolve(dataRoot, 'clean', 'gacc')
  const statePath = resolve(repoRoot, 'state', 'gacc_manifest.json')
  const readRows = async (name: string) => await datasetCsvOrNull(resolve(directory, name), signal) ?? []
  const [raw, derived, state, metrics, inventories] = await Promise.all([
    readRows('china_petroleum_trade_monthly.csv'), readRows('derived_monthly.csv'),
    exists(statePath).then((ok) => ok ? json(statePath) : null),
    exists(resolve(directory, 'metrics.json')).then((ok) => ok ? json(resolve(directory, 'metrics.json')) : null),
    loadChinaProducts(signal).catch(() => ({
      meta: { id: 'china_products_weekly', source: 'Mysteel / Longzhong', frequency: 'weekly', unit: 'metric_tonnes' },
      status: 'error', checkedAt: null, metrics: null, points: []
    }))
  ])
  const all = [...raw, ...derived]
  const keys = [...new Set(all.map((row) => row.series))]
  const dates = [...new Set(all.map((row) => row.period))].sort()
  const byDate = new Map<string, Record<string, string | number | null>>()
  if (dates.length) {
    const cursor = new Date(dates[0] + 'T00:00:00Z')
    const end = dates.at(-1)!
    while (cursor.toISOString().slice(0, 10) <= end) {
      const date = cursor.toISOString().slice(0, 10)
      byDate.set(date, { date, ...Object.fromEntries(keys.map((key) => [key, null])) })
      cursor.setUTCMonth(cursor.getUTCMonth() + 1)
    }
  }
  for (const row of all) byDate.get(row.period)![row.series] = numberOrNull(row.value)
  return {
    status: state?.status ?? 'not_synced', checkedAt: state?.checked_at ?? null,
    errors: state?.errors ?? [], metrics, points: [...byDate.values()], inventories,
    observations: raw.map((row) => ({ ...row, value: numberOrNull(row.value) })),
    netObservations: derived.filter((row) => row.derivation === 'exports_minus_imports').map((row) => ({ ...row, value: numberOrNull(row.value) })),
    meta: { id: 'china_petroleum_trade_monthly', source: 'GACC / China Customs',
      sourceShort: 'GACC', frequency: 'monthly', unit: 'metric_tonnes', releaseSchedule: 'gacc_monthly',
      availableDate: raw.map((r) => r.available_date).filter(Boolean).sort().at(-1) ?? null,
      availabilityQuality: 'Latest posted input date; historical vintages unknown. Reference dates denote calendar months' }
  }
}

/** FRED DCOILWTICO/DCOILBRENTEU republish EIA RWTC/RBRTE and are frozen (config/fred_series.json `collect: false`).
 * The legacy /api/fred ids keep working but serve the canonical EIA series. Mirrors lib/spot_prices.py. */
const CANONICAL_SPOT: Record<string, { dataset: string; seriesId: string; superseded: string; unit?: string }> = {
  wti_daily: { dataset: 'pricing_wti_spot', seriesId: 'RWTC', superseded: 'DCOILWTICO' },
  brent_daily: { dataset: 'pricing_brent_spot', seriesId: 'RBRTE', superseded: 'DCOILBRENTEU' },
  henry_hub_daily: { dataset: 'pricing_henry_hub_spot', seriesId: 'RNGWHHD', superseded: 'DHHNGSP', unit: 'USD/MMBtu' },
}

async function loadSpot(id: string, signal?: AbortSignal) {
  const spot = CANONICAL_SPOT[id]
  const rows = await datasetCsvOrNull(resolve(dataRoot, 'clean', 'eia', `${spot.dataset}.csv`), signal)
  if (rows == null) throw new Error(`EIA spot dataset not found: ${spot.dataset}`)
  if (rows.some((row) => row.series !== spot.seriesId)) throw new Error(`Unexpected EIA series in ${spot.dataset}`)
  return {
    meta: {
      id,
      source: 'U.S. Energy Information Administration',
      sourceShort: 'EIA',
      sourceCode: spot.seriesId,
      frequency: 'daily',
      unit: spot.unit ?? 'USD/barrel',
      availableDate: latestFirstSeen(rows, 'value', true),
      checkedAt: await fetchedAt('eia', spot.dataset),
      releaseSchedule: id === 'henry_hub_daily' ? null : 'fred_daily',
      availabilityQuality: `Collector receipt for the current revision when known. Series values reflect the latest vintage. FRED ${spot.superseded} is a frozen duplicate`
    },
    points: rows.map((row) => ({ date: row.period, value: numberOrNull(row.value) }))
  }
}

export async function loadFred(id: string, signal?: AbortSignal) {
  if (Object.hasOwn(CANONICAL_SPOT, id)) return loadSpot(id, signal)
  const definitions = await json(resolve(configRoot, 'fred_series.json'))
  if (!Object.hasOwn(definitions, id)) throw new HttpRequestError(`Macro dataset not found: ${id}`, 404)
  const definition = definitions[id] as {
    series_id: string; expected_unit?: string; frequency?: string; source_organization?: string
    license_note?: string; publisher?: { release: string; source?: string }
  }
  const release = definition.publisher?.release
  const rows = release ? await datasetCsvOrNull(resolve(dataRoot, 'clean', 'us_macro', `${id}.csv`), signal) ?? [] : []
  const source = definition.publisher?.source ?? (release === 'derived' ? 'Savytskyi Research' :
    release && ['sofr', 'reverse_repo', 'empire'].includes(release) ? 'New York Fed' : 'Federal Reserve Board')
  const publisherStatus = release ? (await json(resolve(dataRoot, '..', 'state/us_macro.json')).catch(() => ({} as Record<string, unknown>)))[release] as { checked_at?: string } | undefined
    : undefined
  return {
    meta: {
      id,
      source: release ? source : definition.source_organization ?? 'Federal Reserve Economic Data',
      sourceShort: release ? source : 'Unavailable',
      sourceCode: definition.series_id,
      frequency: definition.frequency ?? 'daily',
      unit: definition.expected_unit ?? 'USD/barrel',
      licenseNote: definition.license_note,
      availableDate: latestFirstSeen(rows, definition.series_id),
      checkedAt: publisherStatus?.checked_at,
      releaseSchedule: null,
      status: rows.length ? 'ok' : 'unavailable',
      availabilityQuality: release ? 'First seen by this collector. Publication dates may differ.' :
        'FRED collection has ended. A permitted current source is unavailable through this series.',
    },
    points: rows.map(row => ({ date: row.observation_date, value: numberOrNull(row[definition.series_id]) }))
  }
}

export async function loadRigs(signal?: AbortSignal) {
  const rows = await datasetCsv(resolve(dataRoot, 'clean', 'rigs', 'us_rig_count_weekly.csv'), signal)
  return {
    meta: {
      id: 'us_rig_count_weekly',
      source: 'Baker Hughes',
      sourceShort: 'Baker Hughes',
      sourceCode: rows[0]?.series || 'us_rig_count_weekly',
      frequency: 'weekly',
      unit: 'rigs',
      releaseSchedule: 'baker_hughes',
      availableDate: rows.at(-1)?.available_date || null,
      availabilityQuality: rows.at(-1)?.availability_quality || ''
    },
    points: rows.map((row) => ({
      date: row.observation_date,
      source: row.source,
      total: numberOrNull(row.total_rigs),
      oil: numberOrNull(row.oil_rigs),
      gas: numberOrNull(row.gas_rigs),
      misc: numberOrNull(row.misc_rigs),
      residual: numberOrNull(row.component_residual_rigs),
      releaseDate: row.release_date || null,
      availableDate: row.available_date || null,
      downloadedAt: row.downloaded_at || null
    }))
  }
}

// Per-market histories extracted by cftc/41_cl_nymex.py and cftc/42_brent_ice.py (config/cftc_markets.json).
// wti_ice is CFTC 067411: served from its derived dataset so the positioning chart never scans the 200 MB disaggregated one.
// The *_fo ids are the separate futures-and-options combined reports (cftc/43_sync_combined.py, 42_brent_ice.py;
// config/cftc_combined_markets.json): options as delta-adjusted futures equivalents, already including the futures.
const NORMALIZED_COT = {
  wti: { filename: 'cl_nymex', source: 'CFTC', name: 'WTI / NYMEX Crude Oil', releaseSchedule: 'cftc_cot', report: 'futures_only' },
  brent: { filename: 'brent_ice', source: 'ICE', name: 'ICE Brent Crude Futures', releaseSchedule: 'ice_cot', report: 'futures_only' },
  wti_ice: { filename: 'wti_ice', source: 'CFTC', name: 'WTI / ICE Futures Europe', releaseSchedule: 'cftc_cot', report: 'futures_only' },
  wti_fo: {
    filename: 'cl_nymex_fo',
    source: 'CFTC',
    name: 'WTI / NYMEX Crude Oil (futures + options)',
    releaseSchedule: 'cftc_cot',
    report: 'futures_options_combined'
  },
  brent_fo: {
    filename: 'brent_ice_fo',
    source: 'ICE',
    name: 'ICE Brent Crude Futures and Options',
    releaseSchedule: 'ice_cot',
    report: 'futures_options_combined'
  },
  wti_ice_fo: {
    filename: 'wti_ice_fo',
    source: 'CFTC',
    name: 'WTI / ICE Futures Europe (futures + options)',
    releaseSchedule: 'cftc_cot',
    report: 'futures_options_combined'
  }
} as const
type NormalizedCotId = keyof typeof NORMALIZED_COT
export const isNormalizedCot = (id: string): id is NormalizedCotId => Object.hasOwn(NORMALIZED_COT, id)

export async function loadNormalizedCot(id: NormalizedCotId, signal?: AbortSignal) {
  const { filename, source, name, releaseSchedule, report } = NORMALIZED_COT[id]
  const rows = await datasetCsv(resolve(dataRoot, 'clean', 'cftc', `${filename}.csv`), signal)
  // Combined files carry report=disaggregated_futures_options_combined; futures-only files have no report column.
  // Never serve one report under the other's id.
  const fileReport = rows.at(-1)?.report?.endsWith('combined') ? 'futures_options_combined' : 'futures_only'
  if (rows.length && fileReport !== report) throw new Error(`${filename}.csv holds ${fileReport} rows, expected ${report}`)
  const latest = rows.at(-1)
  const revisionFirstSeenAt = latest?.revision_first_seen_at || null
  return {
    meta: {
      id,
      report,
      source: rows.at(-1)?.source || source,
      sourceShort: rows.at(-1)?.source || source,
      sourceCode: filename,
      name,
      marketName: rows.at(-1)?.market_name,
      frequency: 'weekly',
      unit: 'contracts',
      releaseSchedule,
      contractUnit: rows.at(-1)?.unit,
      availabilityQuality: revisionFirstSeenAt ? 'first_seen_normalized' : 'first_seen_unknown',
      availableDate: revisionFirstSeenAt?.slice(0, 10) ?? null,
      reportFirstSeenDate: latest?.available_date || null,
      revisionFirstSeenAt,
      estimatedReleaseDate: rows.at(-1)?.estimated_release_date,
      releaseDate: rows.at(-1)?.release_date || null
    },
    points: rows.map((row, i) => ({
      date: row.observation_date,
      managedNetReportChange: reportChange(i ? { date: rows[i-1].observation_date, net: numberOrNull(rows[i-1].managed_money_net) } : undefined,
        { date: row.observation_date, net: numberOrNull(row.managed_money_net) }, 'net'),
      openInterest: numberOrNull(row.open_interest),
      producerLong: numberOrNull(row.producer_merchant_long),
      producerShort: numberOrNull(row.producer_merchant_short),
      producerNet: numberOrNull(row.producer_merchant_net),
      swapLong: numberOrNull(row.swap_dealer_long),
      swapShort: numberOrNull(row.swap_dealer_short),
      swapNet: numberOrNull(row.swap_dealer_net),
      managedLong: numberOrNull(row.managed_money_long),
      managedShort: numberOrNull(row.managed_money_short),
      managedNet: numberOrNull(row.managed_money_net),
      managedNetPctOi: numberOrNull(row.managed_money_net_pct_oi),
      managedNetChange: row.managed_money_net_wow_change === undefined ? undefined : numberOrNull(row.managed_money_net_wow_change),
      managedNetZ3y: numberOrNull(row.managed_money_net_z3y),
      otherLong: numberOrNull(row.other_reportable_long),
      otherShort: numberOrNull(row.other_reportable_short),
      otherNet: numberOrNull(row.other_reportable_net),
      swapSpread: numberOrNull(row.swap_dealer_spread),
      managedSpread: numberOrNull(row.managed_money_spread),
      otherSpread: numberOrNull(row.other_reportable_spread),
      nonreportableLong: numberOrNull(row.nonreportable_long),
      nonreportableShort: numberOrNull(row.nonreportable_short),
      contractUnit: row.unit || null,
      releaseDate: row.release_date || null,
      estimatedReleaseDate: row.estimated_release_date || null,
      availableDate: row.revision_first_seen_at?.slice(0, 10) || null,
      reportFirstSeenDate: row.available_date || null,
      downloadedAt: row.downloaded_at || null,
      revisionFirstSeenAt: row.revision_first_seen_at || null
    }))
  }
}

type CotCatalogItem = {
  id: string
  source: 'CFTC' | 'ICE'
  key: string
  code: string
  name: string
  latestDate: string
}


const COT_NAME = 'Market_and_Exchange_Names'
const COT_CODE = 'CFTC_Contract_Market_Code'
type CotCatalogData = { items: CotCatalogItem[]; rawCodes: Map<string, string[]> }

async function scanCotCatalogFile(source: 'CFTC' | 'ICE', signal: AbortSignal) {
  // The disaggregated datasets render to ~200 MB of CSV. The storage layer returns one row per distinct
  // (name, code[, report type]): the latest one, which is the only row of its group the rule below can keep, so
  // the catalog is the same as scanning every row (a key's latest row is its group's latest row).
  const by = source === 'ICE' ? [COT_NAME, COT_CODE, 'FutOnly_or_Combined'] : [COT_NAME, COT_CODE]
  const path = resolve(dataRoot, 'clean', 'cftc', `${source.toLowerCase()}_disaggregated_all.csv`)
  const text = await selectDataset(repoRoot, {
    path,
    columns: [...by, 'observation_date'], latest: { by, max: 'observation_date' }
  }, signal)
  const found = new Map<string, CotCatalogItem>()
  const rawCodes = new Map<string, Set<string>>()
  for (const row of parseCsv(text, path)) {
    const get = (column: string) => row[column] ?? ''
    if (source === 'ICE' && get('FutOnly_or_Combined').toLowerCase() !== 'futonly') continue
    // Every code spelling of a market (067651, 67651, 067651.0): generic loads select rows by them.
    const normalized = get(COT_CODE).replace(/\.0$/, '').padStart(6, '0')
    rawCodes.set(normalized, (rawCodes.get(normalized) ?? new Set()).add(get(COT_CODE)))
    const name = get(COT_NAME)
    const rawCode = get(COT_CODE).replace(/\.0$/, '')
    const code = rawCode ? rawCode.padStart(6, '0') : ''
    const key = source === 'CFTC' ? code : name
    const latestDate = get('observation_date')
    if (!name || !key) continue
    const previous = found.get(key)
    if (!previous || latestDate >= previous.latestDate) {
      const slug = key.toLowerCase().replace(/[^a-z0-9]+/g, '-').replace(/^-|-$/g, '')
      found.set(key, { id: `${source.toLowerCase()}-${slug}`, source, key, code, name, latestDate })
    }
  }
  return { items: [...found.values()], rawCodes: new Map([...rawCodes].map(([k, v]) => [k, [...v]])) }
}

const cotCatalogCache = createReadCache<CotCatalogData>({ maxEntries: 1 })

async function cotCatalogData(signal?: AbortSignal) {
  const catalogPaths = ['cftc', 'ice'].map((source) => resolve(dataRoot, 'clean', 'cftc', `${source}_disaggregated_all.csv`))
  const signature = (await Promise.all(catalogPaths.map((path) => datasetStamp(repoRoot, path)))).join(':')
  return cotCatalogCache(signature, shared => Promise.all([scanCotCatalogFile('CFTC', shared), scanCotCatalogFile('ICE', shared)])
      .then(([cftc, ice]) => ({
        rawCodes: cftc.rawCodes,
        items: [
          { id: 'wti', source: 'CFTC' as const, key: '067651', code: '067651', name: 'WTI / NYMEX Crude Oil', latestDate: '' },
          {
            id: 'brent',
            source: 'ICE' as const,
            key: 'ICE Brent Crude Futures - ICE Futures Europe',
            code: '',
            name: 'ICE Brent Crude Futures',
            latestDate: ''
          },
          ...cftc.items.filter((item) => item.key !== '067651'),
          ...ice.items.filter((item) => item.key !== 'ICE Brent Crude Futures - ICE Futures Europe')
        ].sort((a, b) => {
          if (a.id === 'wti') return -1
          if (b.id === 'wti') return 1
          if (a.id === 'brent') return -1
          if (b.id === 'brent') return 1
          return a.name.localeCompare(b.name)
        })
      })), signal)
}

export async function cotCatalog(signal?: AbortSignal) {
  return (await cotCatalogData(signal)).items
}

export async function loadGenericCot(item: CotCatalogItem, combined = false, signal?: AbortSignal) {
  const cacheKey = `cot:${item.id}${combined ? '_fo' : ''}`
  const path = resolve(dataRoot, 'clean', 'cftc', combined ? 'cftc_combined_disaggregated_all.csv' : `${item.source.toLowerCase()}_disaggregated_all.csv`)
  const stamp = await datasetStamp(repoRoot, path)
  const previous = datasetResponseCache.get(cacheKey)
  if (previous?.stamp === stamp) return previous.value
  // Only this market's rows and the columns read below (instead of streaming the whole ~200 MB rendering).
  const where: Record<string, string[]> = item.source === 'CFTC'
    ? { [COT_CODE]: combined && /^\d+$/.test(item.key)
      ? [item.key, String(Number(item.key)), `${item.key}.0`, `${Number(item.key)}.0`]
      : (await cotCatalogData(signal)).rawCodes.get(item.key) ?? [] }
    : { [COT_NAME]: [item.key] }
  const text = await selectDataset(repoRoot, {
    path, where,
    columns: [COT_CODE, COT_NAME, 'FutOnly_or_Combined', 'Prod_Merc_Positions_Long_All', 'Prod_Merc_Positions_Short_All',
      'Swap_Positions_Long_All', 'Swap__Positions_Short_All', 'Swap_Positions_Short_All', 'M_Money_Positions_Long_All',
      'M_Money_Positions_Short_All', 'Open_Interest_All', 'observation_date', 'Contract_Units']
  }, signal)
  const points: TimePoint[] = []
  for (const row of parseCsv(text, path)) {
    const get = (...columns: string[]) => columns.map(column => row[column]).find(Boolean) ?? ''
    const rowCode = get(COT_CODE).replace(/\.0$/, '').padStart(6, '0')
    const rowName = get(COT_NAME)
    if (item.source === 'CFTC' ? rowCode !== item.key : rowName !== item.key) continue
    if (item.source === 'ICE' && get('FutOnly_or_Combined').toLowerCase() !== 'futonly') continue
    const producerLong = numberOrNull(get('Prod_Merc_Positions_Long_All'))
    const producerShort = numberOrNull(get('Prod_Merc_Positions_Short_All'))
    const swapLong = numberOrNull(get('Swap_Positions_Long_All'))
    const swapShort = numberOrNull(row.Swap__Positions_Short_All) ?? numberOrNull(row.Swap_Positions_Short_All)
    const managedLong = numberOrNull(get('M_Money_Positions_Long_All'))
    const managedShort = numberOrNull(get('M_Money_Positions_Short_All'))
    const openInterest = numberOrNull(get('Open_Interest_All'))
    const managedNet = managedLong != null && managedShort != null ? managedLong - managedShort : null
    points.push({
      date: get('observation_date'),
      openInterest,
      producerLong,
      producerShort,
      producerNet: producerLong != null && producerShort != null ? producerLong - producerShort : null,
      swapLong,
      swapShort,
      swapNet: swapLong != null && swapShort != null ? swapLong - swapShort : null,
      managedLong,
      managedShort,
      managedNet,
      managedNetPctOi: managedNet != null && openInterest ? managedNet / openInterest * 100 : null,
      contractUnit: get('Contract_Units') || null
    })
  }
  points.sort((a, b) => a.date.localeCompare(b.date))
  const deduped = [...new Map(points.map((point) => [point.date, point])).values()]
  const finals: TimePoint[] = []
  deduped.forEach((point, index) => {
    const complete = finalCot(point.date, item.source === 'ICE')
    point.managedNetReportChange = reportChange(deduped[index - 1], point, 'managedNet')
    point.managedNetChange = complete ? cotWeeklyChange(finals.at(-1), point, 'managedNet') : null
    while (finals.length && cotWeek(point.date) - cotWeek(finals[0].date) >= 156) finals.shift()
    const sample = [...finals, point].map(p => p.managedNet as number | null)
    point.managedNetZ3y = rollingZ(sample, sample.length - 1)
    if (complete) finals.push(point)
  })
  const result = {
    meta: {
      id: combined ? `${item.id}_fo` : item.id,
      source: item.source,
      sourceShort: item.source,
      sourceCode: item.code || item.key,
      name: item.name,
      marketName: item.name,
      frequency: 'weekly',
      unit: 'contracts',
      releaseSchedule: item.source === 'CFTC' ? 'cftc_cot' : 'ice_cot',
      contractUnit: deduped.at(-1)?.contractUnit,
      availabilityQuality: 'position dates only; historical publication timestamps unknown',
      availableDate: null,
      releaseDate: null
    },
    points: deduped
  }
  putBounded(datasetResponseCache, cacheKey, { stamp, value: result }, MAX_RESPONSE_CACHE)
  return result
}

const jodiFiles: Record<string, string> = {
  production: 'crude_production_kbd',
  demand: 'total_products_demand_kbd',
  exports: 'crude_exports_kbd',
  imports: 'crude_imports_kbd',
  inventories: 'crude_closing_stocks_kbbl',
  'stock-change': 'crude_stock_change_kbd',
  'refinery-intake': 'crude_refinery_intake_kbd'
}

async function jodiManifestDate(id: string) {
  const kind = id === 'demand' ? 'secondary' : 'primary'
  const path = resolve(repoRoot, 'state', `jodi_${kind}_manifest.json`)
  if (!(await exists(path))) return null
  const manifest = await json(path)
  const files = manifest.files as Record<string, Record<string, string>> | undefined
  const years = Object.keys(files ?? {}).sort()
  return years.length ? files?.[years.at(-1)!]?.checked_at_utc ?? null : null
}

export async function loadJodi(id: string, country: string | null, signal?: AbortSignal) {
  const filename = jodiFiles[id]
  if (!filename) throw new Error(`JODI dataset not found: ${id}`)
  const rows = await datasetCsv(resolve(dataRoot, 'clean', 'jodi', `${filename}.csv`), signal)
  const settings = await json(resolve(configRoot, 'settings.json'))
  const countryMapping = await json(resolve(configRoot, 'countries.json'))
  const countryNames = Object.fromEntries((countryMapping.countries as Array<{ iso2: string; display_name: string }>).map(c => [c.iso2, c.display_name]))
  const minimumCoverage = Number(settings.jodi_min_coverage_ratio ?? 0.9)
  const minimumVolumeCoverage = Number(settings.jodi_min_volume_coverage_ratio ?? 0.97)
  const months = new Map<string, Map<string, { value: number; assessment: number | null }>>()
  const availableCountries = new Set<string>()
  for (const row of rows) {
    const value = numberOrNull(row.OBS_VALUE)
    if (value == null || !/^\d{4}-(0[1-9]|1[0-2])$/.test(row.TIME_PERIOD) || !row.REF_AREA) continue
    availableCountries.add(row.REF_AREA)
    if (!months.has(row.TIME_PERIOD)) months.set(row.TIME_PERIOD, new Map())
    months.get(row.TIME_PERIOD)!.set(row.REF_AREA, {
      value,
      assessment: numberOrNull(row.ASSESSMENT_CODE)
    })
  }
  const periods = [...months.keys()].sort()
  const coverage = jodiCoverage(
    periods,
    new Map([...months].map(([period, items]) => [
      period,
      new Map([...items].map(([code, item]) => [
        code,
        item.value
      ]))
    ])),
    minimumCoverage,
    minimumVolumeCoverage
  )
  const points = periods.map((period, index) => {
    const current = months.get(period)!
    const values = [...current.values()]
    const { reportingCount, referenceCount, coverageRatio, volumeCoverageRatio, complete, nonreportingVolume, nonreportingCountries } = coverage[index]
    const value = values.reduce((sum, item) => sum + item.value, 0)
    const previousPeriod = periods[index - 1]
    const previous = previousPeriod && monthIndex(period) - monthIndex(previousPeriod) === 1 ? months.get(previousPeriod)! : null
    let commonCountryChange: number | null = null
    let commonCountryCount = 0
    if (previous) {
      let difference = 0
      for (const [code, item] of current) {
        const prior = previous.get(code)
        if (!prior) continue
        difference += item.value - prior.value
        commonCountryCount += 1
      }
      if (commonCountryCount) commonCountryChange = difference
    }
    const assessedCount = values.filter((item) => item.assessment === 1).length
    const unassessedCount = values.filter((item) => item.assessment === 3).length
    return {
      date: `${period}-01`,
      period,
      value: country ? current.get(country)?.value ?? null : value,
      rawGlobalValue: value,
      gatedValue: complete ? value : null,
      reportingCount,
      referenceCount,
      coverageRatio,
      volumeCoverageRatio,
      complete,
      nonreportingVolume,
      nonreportingCountries,
      commonCountryChange,
      commonCountryCount,
      assessmentCode1Share: reportingCount ? assessedCount / reportingCount : null,
      unassessedShare: reportingCount ? unassessedCount / reportingCount : null
    }
  })
  const first = rows[0] ?? {}
  return {
    meta: {
      id,
      source: 'Joint Organisations Data Initiative Oil',
      sourceShort: 'JODI Oil',
      sourceCode: `${first.ENERGY_PRODUCT || ''} / ${first.FLOW_BREAKDOWN || ''}`,
      frequency: 'monthly',
      unit: first.UNIT_MEASURE || '',
      releaseSchedule: 'jodi_monthly',
      selectedCountry: country,
      availableDate: await jodiManifestDate(id),
      availabilityQuality: 'first-seen collector download; historical publication dates unknown',
      minimumCoverage,
      minimumVolumeCoverage
    },
    countries: [...availableCountries].sort().map((code) => ({ code, name: countryNames?.[code] || code })),
    points
  }
}

const MODEL_TABLES = { features: 'oil_monthly_features.csv', model: 'oil_monthly_model_table.csv' }

export async function loadModel(features: boolean, signal?: AbortSignal) {
  const filename = features ? MODEL_TABLES.features : MODEL_TABLES.model
  const path = resolve(dataRoot, 'model', filename)
  const metaPath = path.replace(/\.csv$/, '.meta.json')
  const metadata = await exists(metaPath) ? await json(metaPath) : null
  const fingerprint = metadata?.[features ? 'features_sha256' : 'model_table_sha256']
  const sha256 = typeof fingerprint === 'string' ? fingerprint : ''
  const build = sha256 ? metadata : null
  // Legacy tables remain inspectable with unknown build provenance.
  const rows = sha256
    ? parseCsv(await selectDataset(repoRoot, { path, expectSha256: sha256 }, signal), path)
    : await datasetCsv(path, signal)
  return {
    meta: {
      id: features ? 'oil_monthly_features' : 'oil_monthly_model_table',
      source: 'Research data pipeline',
      frequency: 'monthly',
      formula: 'simple_balance_kbd = JODI reported crude production - JODI reported total-products demand',
      generatedAt: build?.generated_at ?? null,
      failedCollectionSteps: build?.failed_collection_steps ?? null,
      inputs: build?.inputs ?? null,
      completeness: build?.completeness ?? null
    },
    points: rows.map((row) => Object.fromEntries(Object.entries(row).map(([key, value]) => {
      if (key === 'date' || key.endsWith('_target_date') || key.endsWith('_last_obs_date')) return [key, value || null]
      if (value === 'True' || value === 'False') return [key, value === 'True']
      return [key, numberOrNull(value)]
    })))
  }
}

export async function loadCatalog(signal?: AbortSignal) {
  // Stored datasets directly in each directory (file names, as the former readdir of *.csv listed them). The model
  // namespace is one route for all databases, so its tables are named: a directory would open every database.
  const prefixes = ['data/clean/eia/', 'data/clean/cftc/', 'data/clean/jodi/', 'data/clean/rigs/', 'data/clean/fred/', 'data/clean/us_macro/']
  const modelTables = Object.values(MODEL_TABLES).map(name => `data/model/${name}`)
  const paths = await listNavigationDatasets(repoRoot, [...prefixes, ...modelTables], signal)
  const [eia, cftc, jodi, rigs, fred, publishers] = prefixes
      .map(prefix => paths.filter(path => path.startsWith(prefix))
        .map(path => path.slice(prefix.length)).filter(name => !name.includes('/')))
  const definitions = await json(resolve(configRoot, 'fred_series.json')) as Record<string, { publisher?: object }>
  const macro = new Set([
    ...fred.filter(name => !definitions[name.slice(0, -4)]?.publisher),
    ...publishers.filter(name => definitions[name.slice(0, -4)]?.publisher),
  ])
  return {
    groups: {
      eia: eia.filter((name) => name.endsWith('.csv')),
      cot: cftc.filter((name) => name.endsWith('.csv')),
      jodi: jodi.filter((name) => name.endsWith('.csv')),
      rigs: rigs.filter((name) => name.endsWith('.csv')),
      fred: [...macro].filter(name => name.endsWith('.csv')).sort(),
      model: Object.values(MODEL_TABLES).filter(name => paths.includes(`data/model/${name}`))
    }
  }
}
