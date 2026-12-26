import { readCheckedFile } from '../storage/checkedFile.ts'
import { readFile } from 'node:fs/promises'
import { resolve, sep } from 'node:path'
import { gunzipSync } from 'node:zlib'
import Papa from 'papaparse'
import type { PortWatchEvent, PortWatchOverview, PortWatchSeries, PortWatchSeriesKind, PortWatchSeriesRow } from '../../shared/types/portwatch.ts'

const CLEAN = 'data/clean/portwatch_global'
type Entry = { path: string; sha256: string }
type Manifest = {
  schema_version: number; committed_at: string; computed_at: string; attribution: string
  usage: PortWatchOverview['usage']; datasets: PortWatchOverview['datasets']
  dataset_dates: PortWatchOverview['dataset_dates']
  config: { freshness_days: number; provisional_days: number }
  files: { snapshot: Entry; disruptions: Entry; coverage: Entry; series: Record<PortWatchSeriesKind, Record<string, Entry>> }
}

// Objects are content-addressed and immutable: cache by checksum, re-read current.json on every request.
const cache = new Map<string, unknown>()
const TEXT = new Set(['date', 'quality_flag', 'revision_status', 'retrieved_at'])
const BOOLEAN = new Set(['observed', 'provisional', 'complete'])

async function object(root: string, entry: Entry): Promise<Buffer> {
  const path = resolve(root, entry.path)
  if (!path.startsWith(resolve(root, CLEAN, 'objects') + sep)) throw new Error('Invalid PortWatch object path')
  const content = await readCheckedFile(path, entry.sha256, 'PortWatch snapshot integrity check failed')
  return path.endsWith('.gz') ? gunzipSync(content) : content
}

async function cachedObject<T>(root: string, entry: Entry, parse: (content: Buffer) => T): Promise<T> {
  if (cache.has(entry.sha256)) return cache.get(entry.sha256) as T
  const value = parse(await object(root, entry))
  if (cache.size > 64) cache.clear()
  cache.set(entry.sha256, value)
  return value
}

function csv<T>(content: Buffer): T[] {
  const parsed = Papa.parse<T>(content.toString('utf8'), { header: true, skipEmptyLines: true })
  if (parsed.errors.length) throw new Error('Invalid PortWatch table')
  return parsed.data
}

async function manifest(root: string): Promise<Manifest> {
  const value: Manifest = JSON.parse(await readFile(resolve(root, CLEAN, 'current.json'), 'utf8'))
  if (value.schema_version !== 1) throw new Error('Unsupported PortWatch snapshot')
  return value
}

export function typedSeriesRow(row: Record<string, string>): PortWatchSeriesRow {
  const out: PortWatchSeriesRow = { date: row.date }
  for (const [key, value] of Object.entries(row)) {
    if (TEXT.has(key)) out[key] = value
    else if (BOOLEAN.has(key)) out[key] = value === 'True'
    else out[key] = value === '' ? null : Number(value)
  }
  return out
}

export async function loadPortWatch(root: string): Promise<PortWatchOverview> {
  let health: Record<string, unknown> = {}
  try {
    health = JSON.parse(await readFile(resolve(root, 'state/portwatch_global_health.json'), 'utf8'))
  } catch { /* not collected yet */ }
  const empty: PortWatchOverview = {
    available: false, error: null, loaded_at: new Date().toISOString(), committed_at: null, computed_at: null,
    attribution: 'Sources: UN Global Platform; IMF PortWatch (https://portwatch.imf.org/)', usage: {},
    freshness_days: 14, provisional_days: 14, datasets: {},
    dataset_dates: { ports: { first_date: '', last_date: '' }, chokepoints: { first_date: '', last_date: '' } },
    regions: {}, entities: [], groups: [], events: [], health
  }
  try {
    const current = await manifest(root)
    const [snapshot, events] = await Promise.all([
      cachedObject(root, current.files.snapshot, content => JSON.parse(content.toString('utf8'))),
      cachedObject(root, current.files.disruptions, content => csv<PortWatchEvent>(content))
    ])
    return {
      ...empty, available: true, committed_at: current.committed_at, computed_at: current.computed_at,
      attribution: current.attribution, usage: current.usage, datasets: current.datasets,
      dataset_dates: current.dataset_dates, freshness_days: current.config.freshness_days,
      provisional_days: current.config.provisional_days, regions: snapshot.regions,
      entities: snapshot.entities, groups: snapshot.groups, events
    }
  } catch (error) {
    const message = error instanceof Error ? error.message : 'PortWatch data unavailable'
    const state = typeof health.poll_status === 'string' ? health.poll_status : ''
    const permission = ['permission_required', 'disabled', 'unavailable'].includes(state)
      ? `Collection ${state.replaceAll('_', ' ')}. ${String(health.detail || '')} ` : ''
    const history = message.includes('ENOENT')
      ? 'No PortWatch global history collected yet. Missing data do not mean zero activity.' : message
    return { ...empty, error: permission + history }
  }
}

export async function loadPortWatchSeries(root: string, dataset: string, id: string): Promise<PortWatchSeries> {
  if (!['ports', 'chokepoints', 'groups'].includes(dataset)) throw new Error('Unknown PortWatch dataset')
  const current = await manifest(root)
  const entry = current.files.series[dataset as PortWatchSeriesKind][id]
  if (!entry) throw new Error('PortWatch series not found')
  const rows = await cachedObject(root, entry, content => csv<Record<string, string>>(content).map(typedSeriesRow))
  return { dataset: dataset as PortWatchSeriesKind, id, rows }
}
