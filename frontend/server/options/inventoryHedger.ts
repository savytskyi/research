import { createReadCache } from '../../shared/lib/readCache.ts'
import { parsePythonResponse } from '../infra/pythonCli.ts'
import { HttpRequestError } from '../infra/httpRequest.ts'
import { resolve } from 'node:path'
import type { PythonRunner } from '../infra/pythonCli.ts'
import { runResearchPython } from '../research/positioningResearch.ts'
import { fileStamp } from '../infra/fileStamp.ts'
import { datasetDirectoryInputs } from '../storage/datasets.ts'

// /api/inventory-hedger and /api/inventory-hedger/curve?test=<id> -> `python -m backend.analytics.inventory_hedger.api`.
// A manual research build; Python serves its cache and flags it stale when a newer WPSR week or
// COT report exists. A response is reused until the cache or one of those inputs changes.
const INPUTS = ['data/derived/inventory_hedger/study_v4.json', 'data/derived/inventory_hedger/study.json']
const TEST_ID = /^[a-z0-9_]+(\+[a-z0-9_]+)*\.(cl|sp12|sp13)@\d{1,2}$/

export class InventoryHedgerApiError extends HttpRequestError {}

const cache = createReadCache<unknown>({ maxEntries: 64 })
export async function loadInventoryHedger(root: string, endpoint: 'study' | 'curve', query: URLSearchParams,
  run: PythonRunner = runResearchPython, signal?: AbortSignal): Promise<unknown> {
  const params: Record<string, string> = {}
  for (const [key, value] of query) {
    if (key === 'provenance' && (value === 'strict' || value === 'reconstructed')) params.provenance = value
    else if (endpoint === 'curve' && key === 'test') params.test = value
    else throw new InventoryHedgerApiError(`Unknown inventory-hedger parameter: ${key}`, 400)
  }
  if (endpoint === 'curve' && !TEST_ID.test(params.test ?? '')) throw new InventoryHedgerApiError('curve needs a valid test id', 400)
  const stamps = (await Promise.all([...await datasetDirectoryInputs(root, 'data/clean/eia/', 'data/clean/cftc/'), ...INPUTS.map(f => resolve(root, f))].map(fileStamp))).join('|')
  const key = `${root}\n${stamps}\n${endpoint}:${params.test ?? ''}:${params.provenance ?? 'strict'}`
  return cache(key, sharedSignal => run(['-m', 'backend.analytics.inventory_hedger.api', endpoint, JSON.stringify(params)], root, undefined, sharedSignal).then(stdout => {
    return parsePythonResponse(stdout, InventoryHedgerApiError, 'Inventory-hedger study returned invalid JSON')
  }), signal)
}
