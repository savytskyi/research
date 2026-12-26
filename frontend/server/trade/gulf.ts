import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import type { GulfSnapshot } from '../../shared/types/gulf.ts'

export function applyGulfFreshness(data: GulfSnapshot, now = Date.now()): GulfSnapshot {
  const sources = Object.fromEntries(Object.entries(data.sources).map(([name, s]) => {
    const age = now - Date.parse(s.checked_at || '')
    return [name, { ...s, status: !Number.isFinite(age) || age < 0 || age > 86400000 ? 'stale' : s.status }]
  }))
  const age = data.latest_report ? now - Date.parse(data.latest_report.survey_at || `${data.latest_report.report_date || data.latest_report.published_date}T00:00:00Z`) : Infinity
  const fresh = age >= 0 && age <= 2 * 86400000
  const sourceOK = ['bsee', ...(sources.bsee_newsroom ? ['bsee_newsroom'] : [])].every(name => ['ok', 'partial'].includes(sources[name]?.status))
  const current = fresh && sourceOK && !data.latest_report?.final_report ? data.current_estimated_oil_bpd : null
  return {
    ...data,
    sources,
    current_estimated_oil_bpd: current,
    current_status: current == null ? 'unknown' : 'reported_estimate',
    production_freshness: fresh ? 'fresh' : data.latest_report ? 'stale' : 'unavailable'
  }
}
export async function gulfDisruptions(root: string): Promise<GulfSnapshot | null> {
  try {
    const data = JSON.parse(await readFile(resolve(root, 'data/clean/gulf/disruptions.json'), 'utf8')) as GulfSnapshot
    if (data.schema_version !== 1 || !Array.isArray(data.events) || !Array.isArray(data.reports) || !data.sources) throw new Error('Invalid Gulf disruption snapshot')
    try {
      const health = JSON.parse(await readFile(
        resolve(
          root,
          'state/gulf_sync.json'
        ),
        'utf8'
      )) as {
        sources: GulfSnapshot['sources'];
        snapshot_fetched_at?: string
      }
      data.sources = { ...data.sources, ...health.sources }
      // A concurrent publication must not apply newer poll health to an older snapshot.
      if (health.snapshot_fetched_at && health.snapshot_fetched_at !== data.fetched_at) data.current_estimated_oil_bpd = null
    } catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error }
    return applyGulfFreshness(data)
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null
    throw error
  }
}
