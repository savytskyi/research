import { fetchJson, postJson } from '../../../lib/http.ts'
import { researchApi, type ResearchConfig, type ResearchResult, type SavedResearch } from '../../../lib/quantlabResearch.ts'

const path = `${researchApi}/saved`

export const loadSaved = async (signal: AbortSignal) => (await fetchJson<{ saved: SavedResearch[] }>(path, { signal, cache: 'no-store' })).saved
export const createSaved = (name: string, config: ResearchConfig, provenance: SavedResearch['provenance']) =>
  postJson<SavedResearch>(path, { name, config, provenance })
export const renameSaved = (id: string, name: string) => fetchJson<SavedResearch>(`${path}/${id}`, {
  method: 'PATCH', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ name }),
})
export const deleteSaved = (id: string) => fetchJson<unknown>(`${path}/${id}`, { method: 'DELETE' })

/** The configuration as asked, without the cutoff, which is kept as provenance. */
export function savedParts(result: ResearchResult): [ResearchConfig, SavedResearch['provenance']] {
  const { as_of, from, to, ...config } = result.config
  return [{ ...config, ...(from?.startsWith('1990-01-01') ? {} : { from }), ...(to === as_of ? {} : { to }) }, {
    as_of, created_at: result.created_at, config_sha256: result.config_sha256, result_sha256: result.result_sha256,
    code_revision: result.code_revision, methodology: result.methodology,
  }]
}
