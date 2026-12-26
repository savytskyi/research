import { createHash } from 'node:crypto'
import { energyDb } from '../energy/energyDb.ts'
import { HttpRequestError } from '../infra/httpRequest.ts'

/*
 * Saved Oil Market assessments live in research.duckdb (assessment/history.py, assessment/storage.py) and are read
 * through the persistent storage worker (energy/serve.py operations oil_market*, implemented by assessment/api.py),
 * which rebuilds every snapshot and frozen object and verifies it against its SHA-256 (legacy files included).
 * This module no longer reads history.json or the former filesystem store data/derived/oil_market/cas.
 */
type HistoryEntry = { assessment_id: string; sha256?: string | null; as_of?: string; direction?: string; confidence?: string }

const decoded = new Map<string, unknown>()
const DECODED_LIMIT = 6

function deepFreeze<T>(value: T): T {
  const stack: unknown[] = [value]
  while (stack.length) {
    const item = stack.pop()
    if (item === null || typeof item !== 'object' || Object.isFrozen(item)) continue
    Object.freeze(item)
    for (const child of Object.values(item as Record<string, unknown>)) {
      if (child !== null && typeof child === 'object') stack.push(child)
    }
  }
  return value
}

/** The saved assessment (a deep copy), or with `history` the saved history. Pass `shared` only from code that never
 *  mutates the result or lets parts of it escape into a response: the latest assessment is ~17 MB, and copying it
 *  blocks the event loop for ~0.2-0.4 s. Snapshots are immutable, so each is parsed once per server (by its id). */
export async function loadOilMarket(root: string, id: string | null = null, history = false, shared = false, signal?: AbortSignal) {
  if (id && !/^[a-f0-9]{64}$/.test(id)) throw new HttpRequestError('Invalid assessment ID', 400)
  if (history) {
    try {
      return await energyDb(root).request<HistoryEntry[]>('oil_market', { history: true }, signal)
    }
    catch (error) {
      if ((error as { status?: number }).status === 503) return []
      throw error
    }
  }
  // Only content-addressed snapshots (immutable, verified once) are cached; legacy files are verified on every read.
  const head = await energyDb(root).request<{ assessment_id: string; sha256: string | null; immutable: boolean }>('oil_market', { id, head: true }, signal)
  const hit = head.immutable && head.sha256 ? decoded.get(head.sha256) : undefined
  if (hit !== undefined) return shared ? hit : structuredClone(hit)
  const saved = await energyDb(root).request<{ assessment_id: string }>('oil_market', { id: head.assessment_id }, signal)
  if (saved.assessment_id !== head.assessment_id) throw new Error('Assessment ID mismatch')
  const value = deepFreeze(saved)
  if (head.immutable && head.sha256) {
    decoded.set(head.sha256, value)
    if (decoded.size > DECODED_LIMIT) decoded.delete(decoded.keys().next().value as string)
  }
  return shared ? value : structuredClone(value)
}

export async function loadOilMarketInput(root: string, assessmentId: string, seriesId: string, signal?: AbortSignal) {
  if (!/^[a-f0-9]{64}$/.test(assessmentId)) throw new HttpRequestError('Invalid assessment ID', 400)
  if (!/^[a-zA-Z0-9_/-]+$/.test(seriesId)) throw new HttpRequestError('Invalid input ID', 400)
  return energyDb(root).request<unknown>('oil_market_input', { assessment: assessmentId, series: seriesId }, signal)
}

export async function loadOilMarketEvidence(root: string, assessmentId: string, dimension: string, offset = 0, query = '', signal?: AbortSignal) {
  if (assessmentId && !/^[a-f0-9]{64}$/.test(assessmentId)) throw new HttpRequestError('Invalid assessment ID', 400)
  if (!['supply', 'demand', 'inventories', 'physical', 'positioning'].includes(dimension)) throw new HttpRequestError('Invalid dimension', 400)
  return energyDb(root).request<{ total: number; rows: Array<Record<string, unknown>> }>('oil_market_evidence',
    { assessment: assessmentId, dimension, offset: Number.isSafeInteger(offset) && offset >= 0 ? offset : 0, q: query.slice(0, 200) }, signal)
}

/** Compact canonical labels so other pages never derive their own bullish/bearish reading. */
export async function loadOilMarketLabels(root: string, signal?: AbortSignal) {
  return energyDb(root).request<Record<string, unknown>>('oil_market_labels', {}, signal)
}

/** The data audit summary of the latest assessment (formerly reports/oil_market_data_audit.json). */
export async function loadOilMarketAudit(root: string, signal?: AbortSignal) {
  return energyDb(root).request<Record<string, unknown>>('oil_market_audit', {}, signal)
}

export const sha256 = (bytes: Buffer | string) => createHash('sha256').update(bytes).digest('hex')
