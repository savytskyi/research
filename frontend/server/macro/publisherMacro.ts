import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'

type Snapshot = {
  series: Record<string, { points: Record<string, { value: number | null }> }>
}
type Checks = Record<string, { checked_at?: string; status?: string }>

async function optionalJson<T>(path: string): Promise<T | null> {
  try {
    return JSON.parse(await readFile(path, 'utf8'))
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null
    throw error
  }
}

export async function publisherMacro(root: string, dataset: 'imf_commodity_prices', key: string) {
  const [history, checks] = await Promise.all([
    optionalJson<Snapshot>(resolve(root, 'data/clean/macro_market', dataset + '.json')),
    optionalJson<Checks>(resolve(root, 'state/macro_market.json')),
  ])
  const series = history?.series[key]
  if (!series) return null
  return {
    checkedAt: checks?.[dataset]?.checked_at ?? null,
    syncStatus: checks?.[dataset]?.status ?? null,
    points: Object.entries(series.points).sort(([a], [b]) => a.localeCompare(b))
      .map(([date, { value }]) => ({ date, value })),
  }
}
