import { readCheckedFile } from '../storage/checkedFile.ts'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import type { AsianOilData, AsianSeries } from '../../shared/types/asianOil'

export function asianFreshness(series: AsianSeries, now = Date.now()): AsianSeries {
  const last = series.coverage?.latest_reported_period || ''
  const actualEnd = series.coverage?.latest_reported_end
  let end = NaN
  if (actualEnd && /^\d{4}-\d{2}-\d{2}$/.test(actualEnd)) {
    const parsed = Date.parse(`${actualEnd}T00:00:00Z`)
    if (Number.isFinite(parsed) && new Date(parsed).toISOString().slice(0, 10) === actualEnd) end = parsed
  } else if (/^\d{4}-(0[1-9]|1[0-2])$/.test(last)) {
    const [year, month] = last.split('-').map(Number)
    end = Date.UTC(year, month, 0)
  }
  const age = Math.floor((now - end) / 86400000)
  const limit = series.frequency === 'weekly' ? 21 : series.frequency === 'annual' ? 800 : 150
  return { ...series, stale: !Number.isFinite(age) || age < 0 || age > limit,
    coverage: { ...series.coverage, latest_age_days: Number.isFinite(age) ? age : null } }
}

export async function loadAsianOil(root: string, country: string | null, id: string | null = null): Promise<AsianOilData> {
  country = country?.toUpperCase() || null
  if (country && !['IN', 'JP', 'CN', 'KR'].includes(country)) throw new Error('Unsupported Asian oil country')
  const base = resolve(root, 'data/clean/asian_oil/prepared')
  const data = JSON.parse(await readFile(resolve(base, 'index.json'), 'utf8')) as AsianOilData
  if (data.schema_version !== 1 || !Array.isArray(data.series)) throw new Error('Unsupported Asian oil schema')
  try {
    const state = JSON.parse(await readFile(resolve(root, 'state/asian_oil.json'), 'utf8'))
    for (const [name, status] of Object.entries(state.sources || {})) {
      const compact = Object.fromEntries(Object.entries(status as Record<string, unknown>).filter(([key]) => !['documents', 'queue'].includes(key)))
      if (data.sources[name]) Object.assign(data.sources[name], compact)
      if (data.sources[name] && data.series.some(s => s.source === data.sources[name].source && s.preparation_failed)) data.sources[name].status = 'error'
    }
    data.publication = state.publication
  } catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') throw error }
  data.series = data.series.filter(s => Object.values(data.sources).find(p => p.source === s.source)?.enabled !== false && (!country || s.country === country)).map(s => asianFreshness({
    ...s,
    poll_status: s.preparation_failed ? 'error' : Object.values(data.sources).find(p => p.source === s.source)?.status || s.poll_status
  }))
  if (id) {
    const entry = data.series.find(s => s.id === id)
    if (!entry || !/^objects\/[a-f0-9]{64}\.json$/.test(entry.history_file)) throw new Error('Asian oil history unavailable')
    const content = await readCheckedFile(resolve(base, entry.history_file), entry.history_sha256, 'Asian oil history checksum mismatch')
    const history = JSON.parse(content.toString())
    if (entry.history_file !== `objects/${entry.history_sha256}.json` ||
      ['id', 'source', 'country', 'product', 'metric', 'scope', 'unit'].some(key => history[key] !== entry[key as keyof typeof entry]) ||
      (history.frequency || 'monthly') !== (entry.frequency || 'monthly') || !Array.isArray(history.points)) throw new Error('Asian oil history identity mismatch')
    data.series = [{ ...entry, points: history.points }]
  }
  data.combined_periods = data.combined_periods.filter(p => !country || p.country === country)
  if (country || id) data.comparisons = []
  return data
}
