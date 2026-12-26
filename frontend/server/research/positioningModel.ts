import { createReadCache } from '../../shared/lib/readCache.ts'
import { HttpRequestError } from '../infra/httpRequest.ts'
import { resolve } from 'node:path'
import { parsePythonResponse, pythonCli, type PythonRunner } from '../infra/pythonCli.ts'
import { fileStamp } from '../infra/fileStamp.ts'
import { datasetDirectoryInputs } from '../storage/datasets.ts'

// /api/positioning-model -> `python -m backend.analytics.positioning_model.api model '{}'`. Every statistic stays in
// Python, which also caches the walk-forward result by an input fingerprint (the CL bars live in the ibkr database (ibkr.duckdb),
// which changes all day, so this layer only reuses a response for a few minutes or until an input changes: the COT and
// EIA price datasets or the config).
const INPUTS = ['config/positioning_model.json']
const REUSE_MINUTES = 10

export class PositioningModelApiError extends HttpRequestError {}

export const runPositioningPython = pythonCli('Positioning model', { maxBuffer: 32 * 1024 * 1024, timeout: 120_000 })

const cache = createReadCache<unknown>({ maxEntries: 8 })
export async function loadPositioningModel(root: string, query: URLSearchParams, run: PythonRunner = runPositioningPython,
  now: Date = new Date(), signal?: AbortSignal): Promise<unknown> {
  for (const key of query.keys()) throw new PositioningModelApiError(`Unknown positioning-model parameter: ${key}`, 400)
  const stamps = (await Promise.all([...await datasetDirectoryInputs(root, 'data/clean/eia/', 'data/clean/cftc/'), ...INPUTS.map(f => resolve(root, f))].map(fileStamp))).join('|')
  const bucket = Math.floor(now.getTime() / (REUSE_MINUTES * 60_000))
  const key = `${root}\n${stamps}|${bucket}`
  return cache(key, sharedSignal => run(['-m', 'backend.analytics.positioning_model.api', 'model', '{}'], root, undefined, sharedSignal).then(stdout => {
    return parsePythonResponse(stdout, PositioningModelApiError, 'Positioning model returned invalid JSON')
  }), signal)
}
