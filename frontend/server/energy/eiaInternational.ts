import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { createHash } from 'node:crypto'
import { HttpRequestError } from '../infra/httpRequest.ts'

export async function loadEiaInternational(root: string, id?: string | null, generation?: string | null, now = new Date()) {
  if (id && !/^(monthly|annual)_\d+_[12]_[A-Z0-9]+$|^comparison_\d+$/.test(id)) throw new HttpRequestError('Invalid international series id', 400)
  if (generation && !/^[a-f0-9]{32}$/.test(generation)) throw new HttpRequestError('Invalid international generation', 400)
  const base = resolve(root, 'data/derived/eia_international')
  let catalog
  try {
    catalog = JSON.parse(await readFile(resolve(base, ...(generation ? ['generations', generation] : []), 'catalog.json'), 'utf8'))
  }
  catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT' || id || generation) throw error
    return { series: [], comparisons: [], health: {}, countries_with_numeric_data: 0, methodology: 'International data have not been synchronized yet.' }
  }
  catalog.series = catalog.series.map((meta: { frequency?: string; last_numeric_period?: string | null }) => ({ ...meta, ...currentFreshness(meta, now) }))
  if (!id) {
    try {
      const collector = JSON.parse(await readFile(resolve(root, 'state/eia_international.json'), 'utf8'))
      for (const [name, item] of Object.entries(collector) as Array<[string, { status?: string }]>) {
        catalog.health[name] = {
          ...catalog.health[name],
          ...item,
          ...(catalog.health[name]?.status === 'error' ? {
            status: 'error',
            error: catalog.health[name].error
          } : {})
        }
      }
    }
    catch (error) {
      if ((error as NodeJS.ErrnoException).code !== 'ENOENT') catalog.health.collector_state = {
        status: 'error',
        error: 'Collector state unavailable; serving retained presentation'
      }
    }
    return catalog
  }
  const meta = [...catalog.series, ...catalog.comparisons].find((s: { id: string }) => s.id === id)
  if (!meta || !/^[a-f0-9]{32}$/.test(catalog.generation)) throw new HttpRequestError('International series not found', 404)
  const body = await readFile(resolve(base, 'generations', catalog.generation, 'series', `${id}.json`))
  if (!/^[a-f0-9]{64}$/.test(meta.sha256 || '')) throw new Error('Missing international history checksum')
  if (createHash('sha256').update(body).digest('hex') !== meta.sha256) throw new Error('International history checksum failed')
  const history = JSON.parse(body.toString('utf8'))
  if (history.meta && !id.startsWith('comparison_')) history.meta = { ...history.meta, ...currentFreshness(history.meta, now) }
  return history
}

/** Observation age is evaluated when serving cached data, independently of polls. */
export function currentFreshness(meta: { frequency?: string; last_numeric_period?: string | null }, now = new Date()) {
  const start = meta.last_numeric_period ? new Date(meta.last_numeric_period) : null
  if (!start || !Number.isFinite(start.getTime())) return { reporting_delay_days: null, freshness: 'missing' }
  const end = meta.frequency === 'annual'
    ? Date.UTC(start.getUTCFullYear(), 11, 31)
    : Date.UTC(start.getUTCFullYear(), start.getUTCMonth() + 1, 0)
  const today = Date.UTC(now.getUTCFullYear(), now.getUTCMonth(), now.getUTCDate())
  const age = Math.floor((today - end) / 86400000)
  return { reporting_delay_days: age < 0 ? null : age, freshness: age < 0 ? 'future' : age > (meta.frequency === 'annual' ? 730 : 180) ? 'stale' : 'fresh' }
}
