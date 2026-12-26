import { readCheckedFile } from '../storage/checkedFile.ts'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import type { OfficialProduction } from '../../shared/types/officialProduction'

export async function loadOfficialProduction(root: string, country: string | null, id: string | null = null): Promise<OfficialProduction> {
  country = country?.toUpperCase() || null
  if (country && !['CA', 'BR', 'NO', 'GB'].includes(country)) throw new Error('Unsupported official production country')
  const data = JSON.parse(await readFile(resolve(root, 'data/clean/official_production/prepared/production.json'), 'utf8')) as OfficialProduction
  if (data.schema_version !== 1 || !Array.isArray(data.series)) throw new Error('Unsupported official production schema')
  // A failed preparation must not leave yesterday's successful poll status visible.
  try {
    const state = JSON.parse(await readFile(resolve(root, 'state/official_production.json'), 'utf8'))
    data.sources = state.files || data.sources
    data.publication = state.publication
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error
  }
  const status = new Map(Object.values(data.sources || {}).map(s => [s.source, s.status]))
  data.series = data.series.map(s => ({ ...s, poll_status: status.get(s.source) || s.poll_status }))
  if (id) {
    const entry = data.series.find(s => s.source_series_id === id && (!country || s.country === country))
    if (!entry?.history_file || !/^history\/[a-f0-9]{64}\.json$/.test(entry.history_file)) throw new Error('Official history unavailable')
    const content = await readCheckedFile(resolve(root, 'data/clean/official_production/prepared', entry.history_file), entry.history_sha256 ?? '', 'Official history checksum mismatch')
    const history = JSON.parse(content.toString())
    if (history.source_series_id !== entry.source_series_id || !Array.isArray(history.points)) throw new Error('Official history identity mismatch')
    return { ...data, series: [{ ...entry, points: history.points }], forecasts: [], jodi: [], jodi_comparisons: [], contributions: [] }
  }
  return {
    ...data,
    jodi_comparisons: data.jodi_comparisons?.filter(s => !country || s.country === country),
    series: data.series.filter(s => !country || s.country === country),
    jodi: data.jodi.filter(s => !country || s.country === country),
    forecasts: data.forecasts.filter(s => !country || s.country === country),
    contributions: data.contributions.filter(s => !country || s.country === country)
  }
}
