import { createReadCache } from '../../shared/lib/readCache.ts'
import { resolve } from 'node:path'
import { pythonCli, type PythonRunner } from '../infra/pythonCli.ts'
import { fileStamp } from '../infra/fileStamp.ts'
import { databaseInputs } from '../storage/storagePaths.ts'

// /api/pricing/wti-xop -> `python -m backend.markets.pricing.wti_xop` (WTI futures vs XOP ETF period returns). Every number is computed
// in Python; this layer reuses a response until the CL bars (options DB) or the XOP snapshot change.
const MAX_CACHED = 4

export const runWtiXopPython = pythonCli('WTI vs XOP', { maxBuffer: 16 * 1024 * 1024, timeout: 60_000 })

const cache = createReadCache<unknown>({ maxEntries: MAX_CACHED })
type Envelope = { ok: true; data: unknown } | { ok: false; status: number; error: string }

/** Non-database inputs (root-relative); the CL bars come from ibkr.duckdb (databaseInputs). */
export const WTI_XOP_INPUTS = ['data/clean/pricing/equities/ibkr/XOP.json', 'state/equity_history.json']

export async function loadWtiXop(root: string, run: PythonRunner = runWtiXopPython, signal?: AbortSignal): Promise<unknown> {
  const stamp = (await Promise.all([...await databaseInputs(root, 'ibkr'), ...WTI_XOP_INPUTS.map(f => resolve(root, f))]
    .map(fileStamp))).join('|')
  return cache(`${root}\n${stamp}`, async sharedSignal => {
    const stdout = await run(['-m', 'backend.markets.pricing.wti_xop'], root, undefined, sharedSignal)
    let envelope: Envelope
    try {
      envelope = JSON.parse(stdout)
    } catch {
      throw new Error('WTI vs XOP returned invalid JSON')
    }
    if (!envelope.ok) throw new Error(envelope.error)
    return envelope.data
  }, signal)
}
