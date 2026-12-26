import { createReadCache } from '../../shared/lib/readCache.ts'
import { parsePythonResponse, pythonCli, type PythonRunner } from '../infra/pythonCli.ts'
import { HttpRequestError } from '../infra/httpRequest.ts'
import { existsSync, statSync } from 'node:fs'
import { readFile, readdir } from 'node:fs/promises'
import { createHash } from 'node:crypto'
import { basename, dirname, extname, resolve } from 'node:path'
import type { OptionsAnalyticsResponses, OptionsUnavailable } from '../../shared/types/optionsAnalytics.ts'
import { fileStamp } from '../infra/fileStamp.ts'
import { datasetDirectoryInputs } from '../storage/datasets.ts'
import { databaseInputs } from '../storage/storagePaths.ts'

// /api/options/<endpoint> -> `python -m backend.markets.options.api <endpoint> <params>` (options/api.py). Every
// analytic stays in Python (options/analytics, SQLite); this layer forwards query parameters and
// reuses a response until the options database changes.
export const OPTIONS_ANALYTICS_ENDPOINTS = ['futures', 'expiries', 'snapshots', 'smile', 'oi', 'volume', 'gex', 'chain', 'movers',
  'strike-history', 'heatmap', 'overview', 'expiry-overview', 'option-scan', 'trading-volatility', 'trading-rv',
  // Gamma / GEX dashboard (options/gamma_api.py)
  'gamma-strikes', 'gamma-compare', 'gamma-contracts', 'gamma-contributions', 'gamma-expiry-contributions', 'gamma-term',
  'gamma-profile', 'gamma-flip-history', 'gamma-series', 'gamma-heatmap', 'gamma-walls', 'gamma-oi-changes', 'gamma-oi-coverage',
  'gamma-dealer-scenarios', 'gamma-snapshot-heatmap', 'gamma-calendar',
  // ATM IV term structure across weekly and monthly expiries (options/analytics/iv_term.py)
  'iv-term-structure'] as const
export type OptionsAnalyticsEndpoint = typeof OPTIONS_ANALYTICS_ENDPOINTS[number]

const PARAMETERS = new Set(['symbol', 'on', 'future', 'expiry', 'class', 'as_of', 'compare', 'mode', 'x', 'strike_min',
  'strike_max', 'side', 'against', 'metrics', 'limit', 'strike', 'right', 'start', 'end', 'metric', 'granularity', 'top',
  'cursor', 'include_incomplete', 'rank', 'run', 'scope', 'scenario', 'grid', 'range', 'step', 'depth', 'unit', 'sort', 'days', 'range_pct',
  'iv_expiry', 'iv_class', 'kind', 'price_min', 'price_max', 'move', 'iv_shift', 'elapsed_days', 'min_dte', 'max_dte', 'delta_target', 'delta_band'])
const MAX_CACHED = 200

export class OptionsApiError extends HttpRequestError {}

export type { PythonRunner } from '../infra/pythonCli.ts'

// Options readers can wait on storage before refreshing their snapshot catalog.
export const runPython = pythonCli(
  'Options analytics',
  {
    maxBuffer: 64 * 1024 * 1024,
    timeout: args => args[1] === 'backend.markets.options.api' ? 180_000 : 60_000
  }
)

// Options data lives in options.duckdb (storage/config.py). The web server cannot open DuckDB (one process per file),
// so the data version is the options commit marker (collected-data commits only) plus the file's identity.

/** Application root of the options storage (options/store.py storage_root): OPTIONS_DB may be a legacy path.
 * <r>/data/options/options.sqlite3 or <r>/data/db/options.duckdb -> <r>; a directory or a path without suffix -> itself;
 * any other file <dir>/<name>.<ext> -> <dir>/<name>. Unset -> this checkout. */
export function optionsRoot(root: string): string {
  const value = process.env.OPTIONS_DB
  if (!value) return root
  const path = resolve(value)
  if (path.endsWith('/data/options/options.sqlite3')) return resolve(path, '../../..')
  if (extname(path) === '.duckdb' && basename(dirname(path)) === 'db' && basename(dirname(dirname(path))) === 'data')
    return resolve(path, '../../..')
  if (!extname(path) || (existsSync(path) && statSync(path).isDirectory())) return path
  return path.slice(0, -extname(path).length)
}

/** Inputs of a response: the collected data (options commit marker and database identity), the H.15 rate datasets
 * (via their commit markers), the analytics config, the snapshot attempt log, and the day
 * (futures positions and DTE are relative to today). */
const WITH_PIPELINE_HEALTH = new Set(['chain', 'overview'])
const GAMMA_WITHOUT_LIVE_HEALTH = new Set(['gamma-series', 'gamma-wall-history', 'gamma-flip-history', 'gamma-heatmap'])

async function pipelineStamp(root: string) {
  const state = resolve(root, 'state')
  const files = (await readdir(state).catch(() => [])).filter(name => /^options_pipeline_[A-Z0-9]+\.json$/.test(name)).sort()
  const contents = await Promise.all(files.map(name => readFile(resolve(state, name), 'utf8').catch(() => null)))
  return createHash('sha256').update(JSON.stringify([files, contents])).digest('hex')
}

async function databaseStamp(root: string, endpoint: string, params: Record<string, string>, now: number) {
  const config = resolve(root, 'config/options.json')
  const data = (await Promise.all([...await databaseInputs(optionsRoot(root), 'options'), ...await datasetDirectoryInputs(root, 'data/clean/us_macro/'),
    ...(endpoint === 'trading-rv' ? await databaseInputs(root, 'ibkr') : [])]
    .map(fileStamp))).join('|')
  // The gamma heatmap's slot states also read the snapshot attempt log and the running marker (options/slot_status.py).
  const attempts = ['state/options_sync_history.jsonl', 'state/options_sync_running.json'].map(file => resolve(root, file))
  const inputs = await Promise.all([config, ...attempts].map(fileStamp))
  const health = WITH_PIPELINE_HEALTH.has(endpoint)
  const pipeline = health ? await pipelineStamp(root) : ''
  // Exchange cutoffs, session rollover and configured collection windows use minute boundaries.
  const liveGamma = endpoint.startsWith('gamma-') && !GAMMA_WITHOUT_LIVE_HEALTH.has(endpoint)
    && !params.as_of && !params.run
  const intraday = health || (endpoint === 'expiries' && !params.on) || liveGamma
  const clock = new Date(now).toISOString().slice(0, intraday ? 16 : 10)
  return `${data}|${inputs.join('|')}|${pipeline}|${clock}`
}

export function optionsParameters(query: URLSearchParams) {
  const params: Record<string, string> = {}
  for (const [key, value] of query) {
    if (!PARAMETERS.has(key)) throw new OptionsApiError(`Unknown options parameter: ${key}`, 400)
    if (key in params) throw new OptionsApiError(`Repeated options parameter: ${key}`, 400)
    if (value.length > 200) throw new OptionsApiError(`Options parameter too long: ${key}`, 400)
    params[key] = value
  }
  return params
}

const cache = createReadCache<unknown>({ maxEntries: MAX_CACHED })

export function clearOptionsAnalyticsCache() {
  cache.clear()
}

/** Ready-to-plot options analytics; throws OptionsApiError (400 invalid request / 404 unknown future, expiry, contract). */
export async function loadOptionsAnalytics<E extends OptionsAnalyticsEndpoint>(root: string, endpoint: E | string, query: URLSearchParams,
  run: PythonRunner = runPython, now = Date.now(), signal?: AbortSignal): Promise<OptionsAnalyticsResponses[E] | OptionsUnavailable> {
  if (!(OPTIONS_ANALYTICS_ENDPOINTS as readonly string[]).includes(endpoint)) throw new OptionsApiError(`Options endpoint not found: ${endpoint}`, 404)
  const params = optionsParameters(query)
  const key = `${root}\n${await databaseStamp(root, endpoint, params, now)}\n${endpoint}\n${JSON.stringify(Object.entries(params).sort())}`
  return cache(key, sharedSignal =>
    run(['-m', 'backend.markets.options.api', endpoint, JSON.stringify(params)], root, undefined, sharedSignal).then(stdout => {
      return parsePythonResponse(stdout, OptionsApiError, 'Options analytics returned invalid JSON')
    }), signal) as Promise<OptionsAnalyticsResponses[E] | OptionsUnavailable>
}
