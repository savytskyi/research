import { fetchJson } from '../../lib/http'
import type { Result } from './types'

export const savedPath = '/api/quantlab/saved'
export type SavedRun = { id: string; created_at: string; parameters: Record<string, string>; obsolete?: boolean; obsolete_reasons?: string[] }
export type OpenedRun = SavedRun & { result: Result }
export const savedQuery = (id: string, replay = false) => `${savedPath}?${new URLSearchParams({ id, ...(replay ? { replay: '1' } : {}) })}`

export function loadSavedStudies(signal: AbortSignal) {
  return fetchJson<{ runs: SavedRun[] }>(savedPath, {
    signal, cache: 'no-store', failure: 'Saved studies could not be loaded',
  })
}
