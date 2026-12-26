import { readFile, stat } from 'node:fs/promises'
import { resolve } from 'node:path'
import type { EiOilTradeResponse, EiTradeArea, EiTradeDataset, EiTradeDatasetId, EiTradeProduct, EiTradeRecord } from '../../shared/types/eiOilTrade.ts'

// Energy Institute annual oil trade between trade areas, prepared by energy_institute/oil_trade.py
// from the current all-data workbook. Areas are published areas (a country or a region); no
// country flow is derived from a regional figure, and these annual figures are kept apart from
// the monthly country trade endpoints.

type Snapshot = {
  edition: number | null
  source: string
  source_url: string
  raw_sha256: string
  areas: Record<string, EiTradeArea>
  products: Record<EiTradeProduct, string>
  datasets: Record<EiTradeDatasetId, EiTradeDataset>
  common_notes: string
  limitations: string[]
  reconciled_cells: number
  records: EiTradeRecord[]
}

const FILTERS = ['dataset', 'flow', 'area', 'origin', 'destination', 'product', 'unit', 'year'] as const

const cache = new Map<string, { mtimeMs: number; snapshot: Snapshot }>()

async function readSnapshot(path: string) {
  let mtimeMs: number
  try {
    mtimeMs = (await stat(path)).mtimeMs
  } catch {
    throw new Error('Energy Institute oil trade data not found; run energy_institute/sync.py')
  }
  const previous = cache.get(path)
  if (previous?.mtimeMs === mtimeMs) return previous.snapshot
  const snapshot = JSON.parse(await readFile(path, 'utf8')) as Snapshot
  cache.set(path, { mtimeMs, snapshot })
  return snapshot
}

/** Records matching every given filter; an unknown filter value is an error, not an empty result. */
export function filterTradeRecords(snapshot: Snapshot, params: URLSearchParams) {
  const allowed: Record<(typeof FILTERS)[number], Set<string>> = {
    dataset: new Set(Object.keys(snapshot.datasets)),
    flow: new Set(['imports', 'exports']),
    area: new Set(Object.keys(snapshot.areas)),
    origin: new Set(Object.keys(snapshot.areas)),
    destination: new Set(Object.keys(snapshot.areas)),
    product: new Set(Object.keys(snapshot.products)),
    unit: new Set(['Mt', 'kb/d']),
    year: new Set(snapshot.records.map((record) => String(record.year)))
  }
  const wanted = FILTERS.flatMap((key) => {
    const value = params.get(key)
    if (value == null || value === '') return []
    if (!allowed[key].has(value)) throw new Error(`Energy Institute oil trade ${key} not found: ${value}`)
    return [[key, value] as const]
  })
  return snapshot.records.filter((record) => wanted.every(([key, value]) => String(record[key] ?? '') === value))
}

export async function loadEiOilTrade(repoRoot: string, params: URLSearchParams): Promise<EiOilTradeResponse> {
  const snapshot = await readSnapshot(resolve(repoRoot, 'data', 'clean', 'energy_institute', 'oil_trade.json'))
  // The collector manifest: when this workbook snapshot was last parsed.
  const processedAt = await readFile(resolve(repoRoot, 'state', 'energy_institute.json'), 'utf8')
    .then((text) => (JSON.parse(text) as { processed_at?: string }).processed_at ?? null, () => null)
  return {
    meta: {
      source: 'Energy Institute Statistical Review of World Energy (includes data from FGE NexantECA)',
      edition: snapshot.edition,
      frequency: 'annual',
      sourceUrl: snapshot.source_url,
      rawSha256: snapshot.raw_sha256,
      processedAt,
      availability: 'Revised annual history from the latest edition; the year is the observation year, not a publication date',
      commonNotes: snapshot.common_notes,
      limitations: snapshot.limitations,
      reconciledCells: snapshot.reconciled_cells,
      totalRecords: snapshot.records.length
    },
    areas: snapshot.areas,
    products: snapshot.products,
    datasets: snapshot.datasets,
    records: filterTradeRecords(snapshot, params)
  }
}
