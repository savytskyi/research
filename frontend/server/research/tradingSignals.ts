import { createReadCache } from '../../shared/lib/readCache.ts'
import { HttpRequestError, validateQueryParams } from '../infra/httpRequest.ts'
import { resolve } from 'node:path'
import { parsePythonResponse, pythonCli, type PythonRunner } from '../infra/pythonCli.ts'
import { stampCacheKey } from '../infra/fileStamp.ts'
import { databaseInputs } from '../storage/storagePaths.ts'

// /api/trading-signals/<endpoint> -> `python -m backend.analytics.trading_signals.api <endpoint> <params>`.
// Signals are evaluated by the sync stage and read from the history database; `evaluate` computes a fresh, unstored run.
export const TRADING_SIGNAL_ENDPOINTS = ['monitor', 'signal', 'history', 'pulse', 'reproduce', 'registry', 'evaluate', 'research', 'research_signal',
  'research_event'] as const
export type TradingSignalEndpoint = typeof TRADING_SIGNAL_ENDPOINTS[number]
const PARAMETERS: Record<TradingSignalEndpoint, readonly string[]> = {
  monitor: ['recent_days'], signal: ['id', 'limit'], history: ['limit'], pulse: ['horizon'], reproduce: ['id'], registry: [], evaluate: ['as_of', 'provenance'],
  research: [], research_signal: ['id'], research_event: ['id', 'day']
}
const MAX_CACHED = 50

export class TradingSignalsApiError extends HttpRequestError {}

  // A fresh evaluation calls every engine (about 30 s); stored reads are fast.
export const runTradingSignalsPython = pythonCli('Trading signals', { maxBuffer: 64 * 1024 * 1024, timeout: 240_000 })

export function tradingSignalParameters(endpoint: TradingSignalEndpoint, query: URLSearchParams) {
  return validateQueryParams(query, {
    allowed: PARAMETERS[endpoint],
    label: 'trading-signals',
    ErrorType: TradingSignalsApiError,
    maxLength: 80,
  })
}

const cache = createReadCache<unknown>({ maxEntries: MAX_CACHED })
/** Stored endpoints are cached until the history database or the registry changes (and per minute, for ages); research
 * endpoints until the research database changes. `evaluate` is never cached: it reads every engine's current stores. */
export async function loadTradingSignals(root: string, endpoint: string, query: URLSearchParams,
  run: PythonRunner = runTradingSignalsPython, signal?: AbortSignal): Promise<unknown> {
  if (!(TRADING_SIGNAL_ENDPOINTS as readonly string[]).includes(endpoint)) throw new TradingSignalsApiError(`Trading-signals endpoint not found: ${endpoint}`, 404)
  const name = endpoint as TradingSignalEndpoint
  const params = tradingSignalParameters(name, query)
  const call = (sharedSignal?: AbortSignal) => run(['-m', 'backend.analytics.trading_signals.api', name, JSON.stringify(params)], root, undefined, sharedSignal).then(stdout => {
    return parsePythonResponse(stdout, TradingSignalsApiError, 'Trading signals returned invalid JSON')
  })
  if (name === 'evaluate') return call(signal)
  // Trading-signal history and research both live in research.duckdb.
  const files = [...await databaseInputs(root, 'research'), resolve(root, 'config/trading_signals.json')]
  const key = await stampCacheKey(root, files, new Date().toISOString().slice(0, 16), name, params)
  return cache(key, call, signal)
}
