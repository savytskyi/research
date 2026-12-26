import { loadPublishedDashboard } from './dashboardPublication.ts'
import { HttpRequestError, validateQueryParams } from '../infra/httpRequest.ts'
import { createReadCache } from '../../shared/lib/readCache.ts'
import { resolve } from 'node:path'
import { parsePythonResponse, pythonCli, type PythonRunner } from '../infra/pythonCli.ts'
import { stampCacheKey } from '../infra/fileStamp.ts'
import { databaseInputs } from '../storage/storagePaths.ts'

// /api/market-structure/<endpoint> -> `python -m backend.analytics.market_structure.api <endpoint> <params>`.
// Every statistic stays in Python; this layer validates parameters and reuses a response until an input changes.
export const MARKET_STRUCTURE_ENDPOINTS = ['overview', 'spread', 'signals', 'definitions', 'calendar'] as const
const PARAMETERS = new Set(['id', 'basis'])
const MAX_CACHED = 50

export class MarketStructureApiError extends HttpRequestError {}

export const runMarketStructurePython = pythonCli('Market structure', { maxBuffer: 32 * 1024 * 1024, timeout: 120_000 })

export function marketStructureParameters(query: URLSearchParams) {
  return validateQueryParams(query, {
    allowed: PARAMETERS,
    label: 'market-structure',
    ErrorType: MarketStructureApiError,
    validate: (_key, value) => /^[a-z0-9_]{1,40}$/.test(value),
  })
}

const cache = createReadCache<unknown>({ maxEntries: MAX_CACHED })
/** Inputs: the published pricing index (each republish rewrites it), the energy catalog (and its WAL), the events
 * database, the STEO archive index and the three configurations. Freshness rules count days, so the key also carries
 * a ten-minute clock bucket (one recomputation per bucket at most; a full overview takes several seconds). */
export async function loadMarketStructure(root: string, endpoint: string, query: URLSearchParams,
  run: PythonRunner = runMarketStructurePython, signal?: AbortSignal): Promise<unknown> {
  if (!(MARKET_STRUCTURE_ENDPOINTS as readonly string[]).includes(endpoint)) throw new MarketStructureApiError(`Market-structure endpoint not found: ${endpoint}`, 404)
  const params = marketStructureParameters(query)
  if (run === runMarketStructurePython && (endpoint === 'overview' || endpoint === 'signals')) {
    return loadPublishedDashboard(root, 'market-structure', endpoint, MarketStructureApiError, undefined, undefined, signal)
  }
  // The energy catalog and the events store are in fundamentals.duckdb.
  const files = [resolve(root, 'data/derived/pricing/index.json'), ...await databaseInputs(root, 'fundamentals'),
    resolve(root, 'data/derived/steo/index.json'), resolve(root, 'config/market_structure.json'),
    resolve(root, 'config/inventory_intel.json'), resolve(root, 'config/supply_demand.json')]
  const key = await stampCacheKey(root, files, Math.floor(Date.now() / 600_000), endpoint, params)
  return cache(key, sharedSignal => run(['-m', 'backend.analytics.market_structure.api', endpoint, JSON.stringify(params)], root, undefined, sharedSignal).then(stdout => {
    return parsePythonResponse(stdout, MarketStructureApiError, 'Market structure returned invalid JSON')
  }), signal)
}
