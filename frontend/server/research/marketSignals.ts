import { createReadCache } from '../../shared/lib/readCache.ts'
import { parsePythonResponse, pythonCli, type PythonRunner } from '../infra/pythonCli.ts'
import { stampCacheKey } from '../infra/fileStamp.ts'
import { validateQueryParams, HttpRequestError } from '../infra/httpRequest.ts'
import { resolve } from 'node:path'
import { databaseInputs } from '../storage/storagePaths.ts'

// /api/market-signals/<endpoint> -> `python -m backend.analytics.market_signals.api <endpoint> <params>` (market_signals/api.py).
// Every statistic, score and classification stays in Python; this layer validates parameters and reuses a
// response until the signals database changes.
export const MARKET_SIGNAL_ENDPOINTS = ['ranked', 'signal', 'series', 'changes', 'revisions', 'disagreements', 'digest',
  'status', 'formulas'] as const
export type MarketSignalEndpoint = typeof MARKET_SIGNAL_ENDPOINTS[number]

const PARAMETERS = new Set(['limit', 'min_tier', 'market', 'profile', 'source', 'country', 'direction', 'include_stale',
  'include_revised', 'fresh_only', 'as_of', 'id', 'key', 'history', 'kind', 'since', 'material_only',
  'include_unflagged', 'related'])
const MAX_CACHED = 100

export class MarketSignalsApiError extends HttpRequestError {}

export const runPython = pythonCli('Market signals', { maxBuffer: 64 * 1024 * 1024, timeout: 60_000 })

export function marketSignalParameters(query: URLSearchParams) {
  return validateQueryParams(query, {
    allowed: PARAMETERS,
    label: 'market signals',
    ErrorType: MarketSignalsApiError,
    maxLength: 200,
  })
}

const cache = createReadCache<unknown>({ maxEntries: MAX_CACHED })

/** Ranked signals, evidence records, revisions, disagreements and Telegram digests. Freshness is evaluated at request
 * time in Python, so the cache key includes the current minute. */
export async function loadMarketSignals(root: string, endpoint: string, query: URLSearchParams,
  run: PythonRunner = runPython, signal?: AbortSignal): Promise<unknown> {
  if (!(MARKET_SIGNAL_ENDPOINTS as readonly string[]).includes(endpoint)) throw new MarketSignalsApiError(`Market signals endpoint not found: ${endpoint}`, 404)
  const params = marketSignalParameters(query)
  const files = [...await databaseInputs(root, 'research'), resolve(root, 'config/market_signals.json')]
  const key = await stampCacheKey(root, files, new Date().toISOString().slice(0, 16), endpoint, params)
  return cache(key, sharedSignal => run(['-m', 'backend.analytics.market_signals.api', endpoint, JSON.stringify(params)], root, undefined, sharedSignal).then(stdout => {
    return parsePythonResponse(stdout, MarketSignalsApiError, 'Market signals returned invalid JSON')
  }), signal)
}
