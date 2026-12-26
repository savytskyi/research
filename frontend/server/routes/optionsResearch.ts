import { resolve } from 'node:path'
import { createReadCache } from '../../shared/lib/readCache.ts'
import { fileStamp } from '../infra/fileStamp.ts'
import { HttpRequestError, readJsonBody } from '../infra/httpRequest.ts'
import { parsePythonResponse, pythonCli, unwrapPythonResponse } from '../infra/pythonCli.ts'
import { PythonWorker, PythonWorkerError } from '../infra/pythonWorker.ts'
import { databaseInputs } from '../storage/storagePaths.ts'
import type { Route } from './types.ts'
import { optionsScanRoutes } from './optionsScan.ts'

const unavailable = () => new HttpRequestError('Options research data is temporarily unavailable.', 503)
const invalid = 'Invalid options research response.'
const command = pythonCli('Options research', {
  timeout: args => ['chain', 'expirations'].includes(args[2]) ? 75_000 : 25_000,
  maxBuffer: 8 * 1024 * 1024,
  error: unavailable
})
const prefix = '/api/options/research/'

const reads: Record<string, string[]> = {
  monitor: ['lookback', 'query'],
  instrument: ['instrument', 'lookback'],
  'chain-instruments': []
}
// Archived reads spend more time on imports and exchange calendars than on data. Live broker calls keep their own process.
const archived = new Set(['monitor', 'instrument'])
const MONITOR_FILES = ['config/equities.json', 'config/equity_etfs.json', 'config/equity_universe.json', 'config/historical_volatility.json',
  'state/historical_volatility_config.json', 'state/historical_volatility.json', 'state/equity_listings.json']

const liveActions = {
  expirations: ['instrument', 'provider'],
  chain: ['instrument', 'provider', 'expiry', 'series', 'minStrike', 'maxStrike']
}

async function run(root: string, action: string, params: Record<string, unknown>, signal?: AbortSignal) {
  const payload = JSON.stringify(params)
  const args = ['-m', 'backend.markets.options.research_web', action]
  const stdout = Array.isArray(params.instruments) ? await command([...args, '-'], root, payload, signal) :
    await command([...args, payload], root, undefined, signal)
  return parsePythonResponse(stdout, HttpRequestError, invalid)
}

const workers = new Map<string, PythonWorker>()

async function archivedRead(root: string, action: string, params: Record<string, unknown>, signal?: AbortSignal) {
  let worker = workers.get(root)
  if (!worker) {
    worker = new PythonWorker({ cwd: root, args: ['-m', 'backend.markets.options.research_web', 'serve'],
      timeout: 75_000, idle: 5 * 60_000, keepOnAbort: true })
    workers.set(root, worker)
  }
  try {
    return unwrapPythonResponse(await worker.request(action, params, signal), HttpRequestError, invalid)
  } catch (error) {
    throw error instanceof PythonWorkerError ? unavailable() : error
  }
}

export function stopOptionsResearchWorkers() {
  for (const worker of workers.values()) worker.stop()
  workers.clear()
}

const monitors = createReadCache<unknown>({ maxEntries: 16 })

/** The monitor of unchanged inputs within one minute: expected sessions roll over at minute boundaries, and the daily
 * crypto closes in the busy Deribit database follow the same clock. */
async function monitor(root: string, params: Record<string, string>, signal: AbortSignal) {
  const files = [...await databaseInputs(root, 'options', 'equities'), ...MONITOR_FILES.map(file => resolve(root, file))]
  const key = JSON.stringify([root, Math.floor(Date.now() / 60_000), await Promise.all(files.map(fileStamp)),
    params.lookback, params.query])
  return monitors(key, shared => archivedRead(root, 'monitor', params, shared), signal)
}

export function optionsResearchRoutes(root: string): Route[] {
  return [
    ...optionsScanRoutes(root, prefix),
    ...Object.entries(reads).map(([action, allowed]): Route => ({
      path: prefix + action, response: 'gzip',
      handle: async ({ url, ok, signal }) => {
        const params = Object.fromEntries(url.searchParams)
        if (Object.entries(params).some(([key, value]) => !allowed.includes(key) || value.length > 120)) {
          throw new HttpRequestError('Invalid options research parameters.', 400)
        }
        const read = action === 'monitor' ? monitor(root, params, signal)
          : archived.has(action) ? archivedRead(root, action, params, signal) : run(root, action, params, signal)
        ok(await read)
      }
    })),
    ...Object.entries(liveActions).map(([action, fields]): Route => ({
      path: prefix + action, method: 'POST', response: 'gzip',
      handle: async ({ req, ok, signal }) => {
        const params = await readJsonBody(req)
        if (Object.keys(params).length !== fields.length || fields.some(key =>
          typeof params[key] !== 'string' || params[key].length > 120
        )) {
          throw new HttpRequestError('Invalid options research parameters.', 400)
        }
        ok(await run(root, action, params, signal))
      }
    })),
    {
      path: prefix + 'discover-instrument', methods: ['POST'],
      handle: async ({ req, ok }) => {
        const { symbol, scope, conId } = await readJsonBody(req)
        if (typeof symbol !== 'string' || symbol.length > 120 || typeof scope !== 'string' ||
          (conId != null && (typeof conId !== 'number' || !Number.isSafeInteger(conId) || conId <= 0))) {
          throw new HttpRequestError('Invalid instrument lookup.', 400)
        }
        ok(await run(root, 'discover-instrument', { symbol, scope, conId }))
      }
    },
    {
      path: prefix + 'collection', response: 'gzip',
      methods: ['GET', 'HEAD', 'POST'],
      handle: async ({ req, method, ok, signal }) => {
        if (method !== 'POST') return ok(await run(root, 'collection', {}, signal))
        const { action, instrument, instruments } = await readJsonBody(req, 320 * 1024)
        if (typeof action !== 'string' || (instrument != null && (typeof instrument !== 'string' || instrument.length > 120))) {
          throw new HttpRequestError('Invalid collection action.', 400)
        }
        if (instruments != null && (!['add', 'remove'].includes(action) || !Array.isArray(instruments) ||
          instruments.length > 2500 || instruments.some(key => typeof key !== 'string' || !key || key.length > 120))) {
          throw new HttpRequestError('Invalid collection instruments.', 400)
        }
        ok(await run(root, 'update-collection', { action, instrument, instruments: instruments ?? undefined }))
      }
    }
  ]
}
