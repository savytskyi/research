import { loadPublishedDashboard } from './dashboardPublication.ts'
import { HttpRequestError, validateQueryParams } from '../infra/httpRequest.ts'
import { createReadCache } from '../../shared/lib/readCache.ts'
import { resolve } from 'node:path'
import { parsePythonResponse, pythonCli, type PythonRunner } from '../infra/pythonCli.ts'
import { stampCacheKey } from '../infra/fileStamp.ts'
import { databaseInputs } from '../storage/storagePaths.ts'

// /api/supply-demand/<endpoint> -> `python -m backend.analytics.supply_demand.api <endpoint> <params>`.
// Every statistic stays in Python; this layer validates parameters and reuses a response until an input store changes.
export const SUPPLY_DEMAND_ENDPOINTS = ['overview', 'country', 'signals', 'formulas'] as const
const PARAMETERS = new Set(['as_of', 'country'])
const MAX_CACHED = 50

export class SupplyDemandApiError extends HttpRequestError {}

export const runSupplyDemandPython = pythonCli('Supply & demand intelligence', { maxBuffer: 32 * 1024 * 1024, timeout: 120_000 })

export function supplyDemandParameters(query: URLSearchParams) {
  return validateQueryParams(query, {
    allowed: PARAMETERS,
    label: 'supply-demand',
    ErrorType: SupplyDemandApiError,
    maxLength: 40,
  })
}

const cache = createReadCache<unknown>({ maxEntries: MAX_CACHED })
/** Inputs: the STEO and OPEC indexes, the energy catalog (and its WAL) and the configuration.
 * Freshness depends on the date, so the key also carries the current hour. */
export async function loadSupplyDemand(root: string, endpoint: string, query: URLSearchParams,
  run: PythonRunner = runSupplyDemandPython, signal?: AbortSignal): Promise<unknown> {
  if (!(SUPPLY_DEMAND_ENDPOINTS as readonly string[]).includes(endpoint)) throw new SupplyDemandApiError(`Supply-demand endpoint not found: ${endpoint}`, 404)
  const params = supplyDemandParameters(query)
  const usesHistory = endpoint === 'overview' || endpoint === 'signals'
  if (run === runSupplyDemandPython && !params.as_of && usesHistory) {
    return loadPublishedDashboard(root, 'supply-demand', endpoint, SupplyDemandApiError, undefined, undefined, signal)
  }
  const load = (sharedSignal?: AbortSignal) => run(
    ['-m', 'backend.analytics.supply_demand.api', endpoint, JSON.stringify(params)], root, undefined, sharedSignal
  ).then(stdout => parsePythonResponse(stdout, SupplyDemandApiError, 'Supply & demand intelligence returned invalid JSON'))
  // An edition can be restored without touching the index. The Python
  // extraction cache validates edition files on each historical request.
  if (usesHistory) return load(signal)
  const files = [resolve(root, 'data/derived/steo/index.json'), resolve(root, 'data/derived/opec/index.json'),
    ...await databaseInputs(root, 'fundamentals'),
    resolve(root, 'config/supply_demand.json')]
  const key = await stampCacheKey(root, files, new Date().toISOString().slice(0, 13), endpoint, params)
  return cache(key, load, signal)
}
