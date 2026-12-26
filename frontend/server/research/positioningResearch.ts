import { createReadCache } from '../../shared/lib/readCache.ts'
import { HttpRequestError } from '../infra/httpRequest.ts'
import { resolve } from 'node:path'
import { parsePythonResponse, pythonCli, type PythonRunner } from '../infra/pythonCli.ts'
import { fileStamp } from '../infra/fileStamp.ts'
import { datasetDirectoryInputs } from '../storage/datasets.ts'

// /api/positioning-research and /api/positioning-research/curve?test=<id> -> `python -m backend.analytics.positioning_research.api`.
// The study is a manual research build; Python serves its cache and flags it stale when a
// newer COT report exists. A response is reused until the cache file or the COT data changes.
const INPUTS = ['data/derived/positioning_research/study_v4.json', 'data/derived/positioning_research/study.json']
const TEST_ID = /^[a-z_]+(\.[a-z_0-9]+)+@\d{1,3}$/

export class PositioningResearchApiError extends HttpRequestError {}

export const runResearchPython = pythonCli('Positioning research', { maxBuffer: 64 * 1024 * 1024, timeout: 60_000 })

const cache = createReadCache<unknown>({ maxEntries: 64 })
export async function loadPositioningResearch(root: string, endpoint: 'study' | 'curve', query: URLSearchParams,
  run: PythonRunner = runResearchPython, signal?: AbortSignal): Promise<unknown> {
  const params: Record<string, string> = {}
  for (const [key, value] of query) {
    if (key === 'provenance' && (value === 'strict' || value === 'reconstructed')) params.provenance = value
    else if (endpoint === 'curve' && key === 'test') params.test = value
    else throw new PositioningResearchApiError(`Unknown positioning-research parameter: ${key}`, 400)
  }
  if (endpoint === 'curve' && !TEST_ID.test(params.test ?? '')) throw new PositioningResearchApiError('curve needs a valid test id', 400)
  const stamps = (await Promise.all([...await datasetDirectoryInputs(root, 'data/clean/cftc/'), ...INPUTS.map(f => resolve(root, f))].map(fileStamp))).join('|')
  const key = `${root}\n${stamps}\n${endpoint}:${params.test ?? ''}:${params.provenance ?? 'strict'}`
  return cache(key, sharedSignal => run(['-m', 'backend.analytics.positioning_research.api', endpoint, JSON.stringify(params)], root, undefined, sharedSignal).then(stdout => {
    return parsePythonResponse(stdout, PositioningResearchApiError, 'Positioning research returned invalid JSON')
  }), signal)
}
