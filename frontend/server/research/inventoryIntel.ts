import { loadPublishedDashboard } from './dashboardPublication.ts'
import { HttpRequestError, validateQueryParams } from '../infra/httpRequest.ts'
import { createReadCache } from '../../shared/lib/readCache.ts'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { parsePythonResponse, pythonCli, type PythonRunner } from '../infra/pythonCli.ts'
import { stampCacheKey } from '../infra/fileStamp.ts'
import { datasetDirectoryInputs } from '../storage/datasets.ts'
import { databaseInputs } from '../storage/storagePaths.ts'

// /api/inventory-intel/<endpoint> -> `python -m backend.analytics.inventory_intel.api <endpoint> <params>`.
// Every statistic stays in Python; this layer validates parameters and reuses a response until an input store changes.
export const INVENTORY_ENDPOINTS = [
  'overview',
  'seasonal',
  'signals',
  'formulas',
  'jodi_basket',
  'us_detail',
  'wti_big_four',
  'china_balance',
  'regional_products',
  'eu_crude',
  'eu_crude_breakdown',
  'regional_crude',
  'build_draw',
  'global_stocks'
] as const
const PARAMETERS = new Set(['as_of', 'provenance', 'window', 'metric', 'year', 'product', 'end', 'dataset'])
const MAX_CACHED = 50
// Plain-file inputs from inventory_intel/china_balance.py.
const CHINA_BALANCE_FILES = ['data/clean/asian_oil/nbs.json', 'config/jodi_release_calendar.json']
// inventory_intel/eu_crude.py reads the stored Eurostat stock snapshot of each EU member (config eu_crude.members).
export const EU_CRUDE_MEMBERS = ['AT', 'BE', 'BG', 'CY', 'CZ', 'DE', 'DK', 'EE', 'EL', 'ES', 'FI', 'FR', 'HR', 'HU', 'IE', 'IT', 'LT',
  'LU', 'LV', 'MT', 'NL', 'PL', 'PT', 'RO', 'SE', 'SI', 'SK'] as const
const EU_CRUDE_FILES = EU_CRUDE_MEMBERS.map(geo => `data/clean/eurostat/nrg_stk_oilm_${geo}.json`)
// inventory_intel/regional_crude.py INPUT_FILES (METI crude survey, ANRE stockpiling report) plus the EU and China inputs.
const REGIONAL_CRUDE_FILES = ['data/clean/asian_oil/meti.json', 'data/clean/official_inventories/japan.json',
  ...EU_CRUDE_FILES, ...CHINA_BALANCE_FILES]

export class InventoryApiError extends HttpRequestError {}

export const runInventoryPython = pythonCli('Inventory intelligence', {
  maxBuffer: 32 * 1024 * 1024,
  // Under collection load, archive metadata probes can outlast the standard budget.
  timeout: args => args[2] === 'global_stocks' ? 150_000 : 90_000,
})

export function inventoryParameters(query: URLSearchParams) {
  return validateQueryParams(query, {
    allowed: PARAMETERS,
    label: 'inventory',
    ErrorType: InventoryApiError,
    maxLength: 40,
  })
}

const cache = createReadCache<unknown>({ maxEntries: MAX_CACHED })
const pendingGlobalStocks = createReadCache<unknown>({ maxEntries: 0, ttlMs: 0 })

async function usesDefaultWindow(root: string, window: string | undefined) {
  if (!window) return true
  if (!/^\d+$/.test(window)) return false
  try {
    const cfg = JSON.parse(await readFile(resolve(root, 'config/inventory_intel.json'), 'utf8'))
    return Number(window) === cfg.seasonal.default_window
  } catch {
    return false
  }
}
/** Inputs: the energy catalog (and its WAL), the events database, the STEO archive index, the configuration and the
 * EIA WTI spot file (wti_big_four); china_balance also reads the GACC, NBS and JODI clean files, eu_crude the Eurostat
 * stock snapshots of the 27 EU members (also build_draw), regional_crude those plus the METI and ANRE Japan files.
 * Freshness depends on the clock, so the key also carries the current minute. */
export async function loadInventoryIntel(root: string, endpoint: string, query: URLSearchParams,
  run: PythonRunner = runInventoryPython, signal?: AbortSignal): Promise<unknown> {
  if (!(INVENTORY_ENDPOINTS as readonly string[]).includes(endpoint)) throw new InventoryApiError(`Inventory endpoint not found: ${endpoint}`, 404)
  const params = inventoryParameters(query)
  if (run === runInventoryPython && (endpoint === 'overview' || endpoint === 'signals') && !params.as_of &&
      (params.provenance === undefined || params.provenance === 'reconstructed') &&
      await usesDefaultWindow(root, params.window)) {
    const published = await loadPublishedDashboard(root, 'inventory-intel', endpoint, InventoryApiError,
      params.window ? Number(params.window) : undefined, undefined, signal)
    if (published !== null) return published
  }
  const load = (sharedSignal?: AbortSignal) => run(
    ['-m', 'backend.analytics.inventory_intel.api', endpoint, JSON.stringify(params)], root, undefined, sharedSignal
  ).then(stdout => parsePythonResponse(stdout, InventoryApiError, 'Inventory intelligence returned invalid JSON'))
  // The edition cache checks the prepared files themselves, including repairs
  // under the same index. Unrelated catalog writes cannot invalidate this read.
  if (endpoint === 'global_stocks') {
    const key = await stampCacheKey(root, [resolve(root, 'data/derived/steo/index.json')], '', endpoint, params)
    return pendingGlobalStocks(key, load, signal)
  }
  const files = [...await databaseInputs(root, 'fundamentals'),
    ...await datasetDirectoryInputs(root, 'data/clean/eia/', 'data/clean/gacc/', 'data/clean/jodi/'),
    resolve(root, 'data/derived/steo/index.json'),
    resolve(root, 'config/inventory_intel.json'),
    ...(endpoint === 'china_balance' ? CHINA_BALANCE_FILES.map(f => resolve(root, f)) : []),
    ...(endpoint === 'eu_crude' || endpoint === 'eu_crude_breakdown' || endpoint === 'build_draw' ? EU_CRUDE_FILES.map(f => resolve(root, f)) : []),
    ...(endpoint === 'regional_crude' ? REGIONAL_CRUDE_FILES.map(f => resolve(root, f)) : [])]
  // build_draw only reports a data age in days (and its index takes seconds), so it is keyed per day, not per minute.
  const clock = new Date().toISOString().slice(0, endpoint === 'build_draw' ? 10 : 16)
  const key = await stampCacheKey(root, files, clock, endpoint, params)
  return cache(key, load, signal)
}
