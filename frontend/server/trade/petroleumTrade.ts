import { readCheckedFile } from '../storage/checkedFile.ts'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import type { DetailedTradeIndex } from '../../shared/types/petroleumTrade'

export async function loadPetroleumTrade(root: string, id: string | null) {
  const base = resolve(root, 'data/derived/petroleum_trade')
  const index = JSON.parse(await readFile(resolve(base, 'index.json'), 'utf8')) as DetailedTradeIndex
  if (index.schema_version !== 1 || !Array.isArray(index.slices)) throw new Error('Unsupported detailed trade index')
  if (!id) {
    try {
      const collection = JSON.parse(await readFile(resolve(root, 'state/petroleum_trade_health.json'), 'utf8'))
      index.health = { ...index.health, ...collection, sources: { ...index.health?.sources, ...collection.sources } }
    }
    catch { /* No newer collection attempt available. */ }
    try {
      const national = JSON.parse(await readFile(resolve(root, 'state/bilateral_trade_health.json'), 'utf8'))
      index.health = { ...index.health, sources: { ...index.health?.sources, ...national.sources } }
    } catch { /* Optional national collector status is unavailable. */ }
    try {
      const comtrade = JSON.parse(await readFile(resolve(root, 'state/comtrade_sync.json'), 'utf8'))
      index.health = {
        ...index.health,
        sources: {
          ...index.health?.sources,
          'UN Comtrade': {
            status: comtrade.status || 'unknown',
            detail: comtrade.detail || ''
          }
        }
      }
    } catch { /* Retain the published Comtrade status when no newer attempt exists. */ }
    for (const slice of index.slices) {
      if (/^\d{4}-\d{2}$/.test(slice.last_period)) {
        slice.reporting_age_days = Math.floor((Date.now() - Date.parse(`${slice.last_period}-01T00:00:00Z`)) / 86_400_000)
      }
    }
    return index
  }
  const entry = index.slices.find(s => s.id === id)
  if (!entry) throw new Error('Detailed trade selection is unavailable')
  if (!/^slices\/[a-f0-9]{20}-[a-f0-9]{20}\.json$/.test(entry.file)) throw new Error('Invalid detailed trade shard path')
  const content = await readCheckedFile(resolve(base, entry.file), entry.sha256, 'Detailed trade checksum mismatch')
  return JSON.parse(content.toString('utf8'))
}
