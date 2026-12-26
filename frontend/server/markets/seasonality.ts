import { createReadCache } from '../../shared/lib/readCache.ts'
import { NotPublishedError } from '../infra/notPublished.ts'
import { HttpRequestError } from '../infra/httpRequest.ts'
import { pythonCli, type PythonRunner } from '../infra/pythonCli.ts'
import { fileStamp } from '../infra/fileStamp.ts'
import { datasetInputs } from '../storage/datasets.ts'
import { databaseInputs } from '../storage/storagePaths.ts'

// /api/pricing/seasonality[?exclude=YYYY] -> `python -m backend.markets.pricing.seasonality [--exclude YYYY]` (WTI CL seasonality:
// monthly heatmap, calendar-day seasonal paths, window statistics). Every number is computed in Python from the
// roll-adjusted CL series; this layer reuses a response until the CL bars or the EIA rank files change, so decades of
// history are never recomputed per request or in the browser.
const MAX_CACHED = 8

export const runSeasonalityPython = pythonCli('Seasonality', { maxBuffer: 32 * 1024 * 1024, timeout: 60_000 })

const cache = createReadCache<unknown>({ maxEntries: MAX_CACHED })
type Envelope = { ok: true; data: unknown } | { ok: false; status: number; error: string }

/** A calendar year to leave out of the comparison statistics, null for none, undefined when malformed (HTTP 400). */
export function parseExclude(value: string | null): number | null | undefined {
  if (value == null || value === '') return null
  return /^(19|20)\d{2}$/.test(value) ? Number(value) : undefined
}

export async function loadSeasonality(root: string, exclude: number | null = null, run: PythonRunner = runSeasonalityPython, signal?: AbortSignal): Promise<unknown> {
  const files = await Promise.all([
    databaseInputs(root, 'ibkr'),
    ...[1, 2, 3].map(rank => datasetInputs(root, `data/clean/eia/pricing_wti_m${rank}.csv`)),
  ])
  const stamp = (await Promise.all([...new Set(files.flat())].map(fileStamp))).join('|')
  // The New York date decides the current month and year, so it is part of the key.
  const day = new Intl.DateTimeFormat('en-CA', { timeZone: 'America/New_York' }).format(new Date())
  const key = `${root}\n${stamp}|${day}|${exclude ?? ''}`
  return cache(key, sharedSignal => run(['-m', 'backend.markets.pricing.seasonality', ...(exclude == null ? [] : ['--exclude', String(exclude)])], root, undefined, sharedSignal).then(stdout => {
    let envelope: Envelope
    try {
      envelope = JSON.parse(stdout)
    } catch {
      throw new Error('Seasonality returned invalid JSON')
    }
    if (!envelope.ok && envelope.status === 503) throw new NotPublishedError(envelope.error)
    if (!envelope.ok) throw new HttpRequestError(envelope.error, envelope.status || 500)
    return envelope.data
  }), signal)
}
