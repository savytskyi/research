import { resolve } from 'node:path'
import { HttpRequestError } from '../infra/httpRequest.ts'
import { isObject, jsonFolder, validName } from './jsonFolder.ts'

export type SavedResearch = {
  id: string; name: string; created_at: string; updated_at: string
  config: Record<string, unknown>
  /** What produced the result that was saved: cutoff, hashes, versions. Never the result or its prices. */
  provenance: Record<string, unknown>
}

const PROVENANCE = ['as_of', 'created_at', 'config_sha256', 'result_sha256', 'code_revision', 'methodology']

/** Research configurations, next to the other private QuantLab reports. */
export function savedResearch(root: string) {
  const items = jsonFolder<SavedResearch>(resolve(root, 'reports/quantlab/research'), 'Saved research not found', 500)
  return {
    list: items.list,
    remove: items.remove,
    async create(body: Record<string, unknown>) {
      const { config, provenance = {} } = body
      if (!isObject(config) || typeof config.signal !== 'string' || !isObject(provenance)) {
        throw new HttpRequestError('Invalid research configuration', 400)
      }
      return items.create({ name: validName(body.name), config,
        provenance: Object.fromEntries(PROVENANCE.filter(key => key in provenance).map(key => [key, provenance[key]])) })
    },
    async rename(id: string, body: Record<string, unknown>) {
      return items.write({ ...await items.read(id), name: validName(body.name), updated_at: new Date().toISOString() })
    },
  }
}
