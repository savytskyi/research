import { currentClaims, decodeInference, latestRevisions, noticeConflicts } from './physicalContract.ts'
import { readFile } from 'node:fs/promises'
import { createReadStream } from 'node:fs'
import { pipeline } from 'node:stream/promises'
import { createGunzip } from 'node:zlib'
import { resolve, sep } from 'node:path'
import { createHash, randomUUID } from 'node:crypto'
import Papa from 'papaparse'
import { selectDataset, type SelectRequest } from '../storage/datasets.ts'
import { createReadCache } from '../../shared/lib/readCache.ts'
import { HttpRequestError } from '../infra/httpRequest.ts'
import { COMPARISON_KEY } from '../../shared/types/physical.ts'
import type { InfrastructureStatus, PhysicalResponse, PhysicalRow, PhysicalSource } from '../../shared/types/physical.ts'

const parse = (content: string): PhysicalRow[] => {
  const result = Papa.parse<PhysicalRow>(content, { header: true, skipEmptyLines: true, delimiter: ',' })
  if (result.errors.length) throw new Error('Invalid processed CSV')
  return result.data
}
// The rows each table contributes to the response, as storage selections: filtered in DuckDB, so only these rows
// cross the process boundary (a PortWatch daily edition renders to ~250 MB of CSV; two ports are needed).
const tankerCalls = { source_field: ['portcalls_tanker'], unit: ['calls'], vessel_category: ['tanker'] }
const TABLE_ROWS: Record<string, SelectRequest['where']> = {
  port_activity_daily: { port_id: ['port570', 'port1091'], ...tankerCalls },
  port_activity_revisions: { port_id: ['port570', 'port1091'], ...tankerCalls },
  port_activity_features_daily: { port_id: ['port570'], ...tankerCalls },
  saudi_port_comparisons_daily: { comparison: ['yanbu_king_fahd_vs_ras_tanura'], source_field: ['portcalls_tanker'], unit: ['calls'] }
}
const LINE_END = 10

/** Rows of a compressed archive that mention `text`. PortWatch archives hold about 850,000 rows for a few thousand
 * needed ones, so only those lines reach the CSV parser; the digest covers the whole file. */
async function readArchive(path: string, expected: string, text: string, signal?: AbortSignal) {
  const digest = createHash('sha256')
  const input = createReadStream(path)
  input.on('data', chunk => digest.update(chunk))
  const lines: string[] = []
  await pipeline(input, createGunzip({ chunkSize: 1024 * 1024 }), async decoded => {
    let rest: Buffer = Buffer.alloc(0)
    const collect = (block: Buffer) => {
      let next = 0
      if (!lines.length && block.length) {
        next = block.indexOf(LINE_END) + 1 || block.length
        lines.push(block.toString('utf8', 0, next))
      }
      while (next < block.length) {
        const at = block.indexOf(text, next)
        if (at === -1) break
        const start = Math.max(next, block.lastIndexOf(LINE_END, at) + 1)
        next = block.indexOf(LINE_END, at) + 1 || block.length
        lines.push(block.toString('utf8', start, next))
      }
    }
    for await (const chunk of decoded as AsyncIterable<Buffer>) {
      const first = chunk.indexOf(LINE_END) + 1
      const end = chunk.lastIndexOf(LINE_END) + 1
      if (first) collect(Buffer.concat([rest, chunk.subarray(0, first)]))
      collect(chunk.subarray(first, end))
      rest = Buffer.concat([first ? Buffer.alloc(0) : rest, chunk.subarray(end)])
    }
    collect(rest)
  }, { signal })
  if (digest.digest('hex') !== expected) throw new Error('Processed snapshot integrity check failed')
  return parse(lines.join(''))
}

async function readSelected(root: string, path: string, expected: string, table: string, signal?: AbortSignal) {
  // Tabular editions are stored datasets (server/datasets.ts). Manifests record the SHA-256 of their canonical CSV
  // rendering; the storage layer checks it (cached per edition) and returns only the selected rows, in one process
  // for all tables of the response. Compressed archives (.csv.gz) stay plain files.
  const where = TABLE_ROWS[table]
  const rows = path.endsWith('.gz')
    ? await readArchive(path, expected, where?.source_field[0] ?? '', signal)
    : parse(await selectDataset(root, { path, expectSha256: expected, where }, signal))
  return where ? rows.filter(row => Object.entries(where).every(([column, values]) => values.includes(row[column] ?? ''))) : rows
}
const selectedPort = (r: PhysicalRow) => r.port_id === 'port570' && r.source_field === 'portcalls_tanker' && r.unit === 'calls' && r.vessel_category === 'tanker'
const message = (error: unknown) => error instanceof Error ? error.message : 'Dataset unavailable'
type Manifest = { coverage?: PhysicalResponse['ngaCoverage']; files: Record<string, { path: string; sha256: string }> }

// The global source ledger stays on disk. Send only relevant history and the
// exact cancellation evidence referenced by current warnings to the dashboard.
export function selectNgaHistory(warnings: PhysicalRow[], ledger: PhysicalRow[]): PhysicalRow[] {
  const recordIds = new Set(warnings.map(row => row.record_id))
  const evidenceIds = new Set(warnings.map(row => row.cancellation_revision_id).filter(Boolean))
  return ledger.filter(row => {
    if (recordIds.has(row.record_id) || evidenceIds.has(row.revision_id)) return true
    try {
      const regions: unknown = JSON.parse(row.region_matches_json)
      const assets: unknown = JSON.parse(row.infrastructure_matches_json || '[]')
      return (Array.isArray(regions) && regions.length > 0) || (Array.isArray(assets) && assets.length > 0)
    } catch { return false }
  })
}

const noticeNames = ['ukmto', 'jmic', 'libya_noc', 'iraq_somo', 'cpc', 'marad']
const evidenceNames = ['firms', 'gdacs', 'flare_context'] as const
const SOURCES: Record<string, string[]> = {
  aramco: ['claims', 'articles'],
  saudi_energy: [],
  portwatch: ['port_activity_daily', 'port_activity_revisions', 'port_activity_features_daily', 'saudi_port_comparisons_daily'],
  gfw: ['vessel_activity', 'vessel_activity_revisions', 'tanker_activity_daily'],
  copernicus: ['satellite_observations'],
  nga: ['warnings', 'revisions'],
  ...Object.fromEntries(noticeNames.map(name => [name, ['claims', 'articles']])),
  ...Object.fromEntries(evidenceNames.map(name => [name, ['display_observations', 'display_coverage', 'display_indicators']]))
}

/** A small file or selection that decides which tables a response is built from. */
type Input = { text: string } | { error: string }
type Inputs = Record<string, Input>

async function input(read: Promise<string>, signal?: AbortSignal): Promise<Input> {
  try {
    return { text: await read }
  } catch (error) {
    signal?.throwIfAborted()
    return { error: message(error) }
  }
}
function content(value: Input) {
  if ('error' in value) throw new Error(value.error)
  return value.text
}
const manifestPath = (source: string) => `data/clean/${source}/current.json`
const healthPath = (source: string) => `state/${source}_health.json`
const REGIONS = 'data/derived/satellite_evidence_regions.json'
const INFERENCE = 'data/derived/infrastructure_status_daily.csv'
const inputFile = (root: string, path: string, signal?: AbortSignal) =>
  input(readFile(resolve(root, path), { encoding: 'utf8', signal }), signal)

/** The health and manifest files. Manifests name immutable tables by digest. */
async function readFiles(root: string, signal?: AbortSignal): Promise<Inputs> {
  const files = [REGIONS, ...Object.entries(SOURCES).flatMap(([name, tables]) =>
    tables.length ? [healthPath(name), manifestPath(name)] : [healthPath(name)])]
  return Object.fromEntries(await Promise.all(files.map(async path => [path, await inputFile(root, path, signal)] as const)))
}

// Digest-validated table editions: all current ones (33 at most) and a few replaced ones.
const tables = createReadCache<PhysicalRow[]>({ maxEntries: 40 })

async function loadTable(root: string, source: string, name: string, manifest: Manifest, signal?: AbortSignal): Promise<PhysicalRow[]> {
  const entry = manifest.files[name]
  if (!entry) throw new Error(`Processed table unavailable: ${name}`)
  const path = resolve(root, entry.path)
  if (!path.startsWith(resolve(root, 'data/clean', source) + sep)) throw new Error('Invalid processed dataset path')
  return tables(JSON.stringify([name, path, entry.sha256]), shared => readTable(root, path, entry.sha256, name, shared), signal)
}

async function readTable(root: string, path: string, expected: string, name: string, signal: AbortSignal): Promise<PhysicalRow[]> {
  if (name === 'articles') {
    const bytes = await readFile(path, { signal })
    if (createHash('sha256').update(bytes).digest('hex') !== expected) throw new Error('Processed snapshot integrity check failed')
    const articles = JSON.parse(bytes.toString('utf8'))
    if (!Array.isArray(articles) || articles.some(row => !row || typeof row.record_id !== 'string' || typeof row.revision_id !== 'string')) throw new Error('Invalid article ledger')
    // Only the shared provenance strings are needed, not full article bodies.
    return articles.map(row => Object.fromEntries(Object.entries(row).filter(([, value]) => typeof value === 'string'))) as PhysicalRow[]
  }
  return readSelected(root, path, expected, name, signal)
}

async function loadSources(root: string, files: Inputs, signal?: AbortSignal) {
  let complete = true
  async function source(name: string) {
    let health: PhysicalRow
    try {
      const value = JSON.parse(content(files[healthPath(name)]))
      if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error('Invalid collector health')
      health = Object.fromEntries(Object.entries(value).filter((entry): entry is [string, string] => typeof entry[1] === 'string'))
    } catch {
      health = { detail: 'Collector health unavailable' }
    }
    const names = SOURCES[name]
    if (!names.length) return { health, error: null, tables: {} as Record<string, PhysicalRow[]> }
    const current = files[manifestPath(name)]
    try {
      const manifest: Manifest = JSON.parse(content(current))
      // Any failure fails the source, so a partially read generation is never mixed with other tables.
      const tables = Object.fromEntries(await Promise.all(names.map(async table =>
        [table, await loadTable(root, name, table, manifest, signal)] as const)))
      return { health, error: null, tables, coverage: manifest.coverage }
    } catch (error) {
      signal?.throwIfAborted()
      // A table that could not be read may be readable next time, with the same manifest.
      if ('text' in current) complete = false
      return {
        health,
        error: message(error).includes('ENOENT') ? 'Processed dataset unavailable' : message(error),
        tables: {} as Record<string, PhysicalRow[]>
      }
    }
  }
  const sources = Object.fromEntries(await Promise.all(Object.keys(SOURCES).map(async name => [name, await source(name)] as const)))
  return { sources, complete }
}

/** Everything a response is built from. */
async function readInputs(root: string, signal?: AbortSignal) {
  const files = await readFiles(root, signal)
  const [loaded, inference] = await Promise.all([
    loadSources(root, files, signal),
    input(selectDataset(root, { path: INFERENCE, where: { asset_id: ['sa_east_west_pipeline'] } }, signal), signal)
  ])
  return { ...loaded, files, inferenceTable: inference }
}

function buildPhysical({ sources, files, inferenceTable }: Awaited<ReturnType<typeof readInputs>>): Omit<PhysicalResponse, 'loadedAt'> {
  const { aramco, saudi_energy: ministry, portwatch: port, gfw, copernicus: satellite, nga } = sources
  const notices = noticeNames.map(name => sources[name])
  const evidence = evidenceNames.map(name => sources[name])
  let satelliteRegions: PhysicalResponse['satelliteRegions']
  try {
    const prepared = JSON.parse(content(files[REGIONS]))
    if (Array.isArray(prepared.rois) && Array.isArray(prepared.coverage_gaps)) satelliteRegions = prepared
  } catch { /* Missing geography is explicit until the next collector sync. */ }
  let inference: InfrastructureStatus | null = null
  let inferenceError: string | null = null
  try {
    const rows = parse(content(inferenceTable))
    const row = rows.filter(r => r.asset_id === 'sa_east_west_pipeline').sort((a, b) => a.as_of_at.localeCompare(b.as_of_at)).at(-1)
    if (!row) throw new Error('No inference for this asset')
    inference = decodeInference(row)
  } catch (error) {
    inferenceError = message(error).includes('ENOENT') ? 'Inference dataset unavailable' : message(error)
  }
  const pack = (input: typeof aramco, rows: PhysicalRow[]): PhysicalSource => ({ health: input.health, error: input.error, rows })
  const sort = (rows: PhysicalRow[]) => [...rows].sort((a, b) => (a.observed_at || a.observation_at || a.acquisition_at || a.observation_date || a.date || a.published_at || a.publication_date || '').localeCompare(b.observed_at || b.observation_at || b.acquisition_at || b.observation_date || b.date || b.published_at || b.publication_date || ''))
  const officialRows = (aramco.tables.claims ?? []).filter(r => r.asset_id === 'sa_east_west_pipeline' || r.region_id === 'sa_yanbu')
  const officialCurrent = currentClaims(officialRows, aramco.tables.articles ?? [])
  const currentIds = new Set(officialCurrent.map(row => row.revision_id))
  const wantedRefs = new Set(inference?.evidence_revision_ids_json ?? [])
  const evidenceRecords = Object.fromEntries([
    ...officialRows, ...notices.flatMap(input => input.tables.claims ?? []), ...(port.tables.port_activity_revisions ?? []),
    ...(gfw.tables.vessel_activity_revisions ?? []), ...(satellite.tables.satellite_observations ?? [])
  ].filter(row => wantedRefs.has(row.revision_id)).map(row => [row.revision_id, row]))
  const currentNotices = notices.flatMap(input => currentClaims(input.tables.claims ?? [], input.tables.articles ?? []))
  return {
    ngaCoverage: 'coverage' in nga ? nga.coverage : undefined,
    ngaWarnings: pack(nga, nga.tables.warnings ?? []),
    ngaHistory: selectNgaHistory(nga.tables.warnings ?? [], nga.tables.revisions ?? []),
    satelliteRegions,
    satelliteEvidence: Object.fromEntries(evidenceNames.map((name, index) => [name,
      pack(evidence[index], sort(evidence[index].tables.display_observations ?? []))])) as PhysicalResponse['satelliteEvidence'],
    satelliteIndicators: evidence.flatMap(input => input.tables.display_indicators ?? []).map(withoutReferences),
    satelliteCoverage: evidence.flatMap(input => input.tables.display_coverage ?? []).map(row => ({ source: row.source, roi_id: row.roi_id })),
    noticeConflicts: noticeConflicts(currentNotices),
    noticeSources: Object.fromEntries(noticeNames.map((name, index) => {
      const input = notices[index]
      return [name, pack(input, sort(currentClaims(input.tables.claims ?? [], input.tables.articles ?? [])))]
    })),
    noticeHistory: sort(notices.flatMap(input => {
      const rows = input.tables.claims ?? []
      const current = new Set(currentClaims(rows, input.tables.articles ?? []).map(row => row.revision_id))
      return rows.filter(row => !current.has(row.revision_id))
    })),
    evidenceRecords,
    officialHistory: sort(officialRows.filter(row => !currentIds.has(row.revision_id))),
    inference,
    inferenceError,
    sources: {
      aramco: pack(aramco, officialCurrent.sort((a, b) => a.published_at.localeCompare(b.published_at))),
      saudi_energy: pack(ministry, []),
      portwatch: pack(port, sort((port.tables.port_activity_daily ?? []).filter(selectedPort)).slice(-365)),
      gfw: pack(gfw, sort((gfw.tables.vessel_activity ?? []).filter(r => r.zone_id === 'yanbu_crude_terminal'))),
      copernicus: pack(
        satellite,
        sort(latestRevisions(satellite.tables.satellite_observations ?? []).filter(r => [
          'yanbu_crude_terminal',
          'yanbu_anchorage'
        ].includes(r.roi_id) && r.processing_status !== 'outside_roi'))
      )
    },
    comparisonObservations: sort((port.tables.port_activity_daily ?? []).filter(r => r.port_id === 'port1091')).slice(-365),
    features: sort((port.tables.port_activity_features_daily ?? []).filter(selectedPort)).slice(-365),
    comparisons: sort((port.tables.saudi_port_comparisons_daily ?? []).filter(r => r.comparison === 'yanbu_king_fahd_vs_ras_tanura' && r.source_field === 'portcalls_tanker' && r.unit === 'calls')).slice(-365),
    tankers: sort((gfw.tables.tanker_activity_daily ?? []).filter(r => r.zone_id === 'yanbu_crude_terminal' && r.unit === 'events' && [
      'tanker_arrivals',
      'tanker_departures'
    ].includes(r.metric)))
  }
}

/** The physical evidence of the current inputs. */
export async function loadPhysical(root: string, signal?: AbortSignal) {
  return buildPhysical(await readInputs(root, signal))
}

// A restarted server may build a different response from the same inputs.
const serverRun = randomUUID()
const bodies = createReadCache<Buffer>({ maxEntries: 1 })

/** The current response and its tag, null while a published table cannot be read. The body is built only when asked for. */
export async function currentPhysical(root: string, signal?: AbortSignal) {
  const inputs = await readInputs(root, signal)
  const build = async () => Buffer.from(JSON.stringify(buildPhysical(inputs)))
  if (!inputs.complete) return { tag: null, body: build }
  const { files, inferenceTable } = inputs
  const tag = `W/"${createHash('sha256').update(JSON.stringify([serverRun, root, files, inferenceTable])).digest('hex')}"`
  return { tag, body: () => bodies(tag, build, signal) }
}

// The revisions behind a comparison are nearly half of all evidence text, and shown for one comparison at a time.
const withoutReferences = (row: PhysicalRow): PhysicalRow =>
  Object.fromEntries(Object.entries(row).filter(([column]) => column !== 'evidence_revision_ids_json'))

/** One complete comparison row of the current edition. */
export async function loadSatelliteComparison(root: string, params: URLSearchParams, signal?: AbortSignal): Promise<PhysicalRow> {
  const source = params.get('source') ?? ''
  if (!evidenceNames.some(name => name === source)) throw new HttpRequestError('Unknown evidence source', 400)
  const manifest: Manifest = JSON.parse(content(await inputFile(root, manifestPath(source), signal)))
  const rows = await loadTable(root, source, 'display_indicators', manifest, signal)
  const row = rows.find(item => COMPARISON_KEY.every(column => item[column] === params.get(column)))
  if (!row) throw new HttpRequestError('This comparison has been replaced. Refresh the page data.', 404)
  return row
}
