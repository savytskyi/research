import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { HttpRequestError } from '../infra/httpRequest.ts'

export async function loadEiaPetroleum(root: string, id?: string | null, generation?: string | null) {
  if (id && !/^[A-Za-z0-9_-]+$/.test(id)) throw new HttpRequestError('Invalid EIA petroleum series id', 400)
  if (generation && !/^[a-f0-9]{32}$/.test(generation)) throw new HttpRequestError('Invalid EIA petroleum generation', 400)
  const base = resolve(root, 'data/derived/eia_petroleum')
  let catalog
  try {
    catalog = JSON.parse(await readFile(resolve(base, ...(generation ? ['generations', generation] : []), 'catalog.json'), 'utf8'))
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT' || id || generation) throw error
    return { generated_at: null, series: [], health: {}, methodology: 'EIA petroleum data have not been synchronized yet.' }
  }
  if (!id) {
    const health = { ...(catalog.health || {}) }
    await Promise.all(['eia_petroleum', 'eia_company'].map(async name => {
      try {
        health[name] = JSON.parse(await readFile(resolve(root, 'state', `${name}.json`), 'utf8'))
      }
      catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') health[name] = {
          status: 'error',
          error: 'Synchronization metadata could not be loaded'
        } }
    }))
    return { ...catalog, health }
  }
  if (!catalog.series.some((meta: { id: string }) => meta.id === id)) throw new HttpRequestError('EIA petroleum series not found', 404)
  const version = catalog.generation
  if (version && !/^[a-f0-9]{32}$/.test(version)) throw new Error('Invalid EIA petroleum generation')
  return JSON.parse(await readFile(resolve(base, ...(version ? ['generations', version] : []), 'series', `${id}.json`), 'utf8'))
}
