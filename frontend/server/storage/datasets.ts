/**
 * Tabular datasets (any `.csv` path under data/clean/, data/derived/, data/model/, data/asof/, data/events/, including
 * `.../versions/<generation>/<name>.csv` editions) live as typed rows in the DuckDB databases; no CSV file exists at
 * those paths. The web server never opens a database (DuckDB allows one writing process per file), so it reads them
 * through the storage CLI (storage/__main__.py):
 *
 *   python -m backend.storage serve   buffered read, list and batched select
 *   python -m backend.storage read    dedicated line reader for large datasets
 *
 * The canonical rendering keeps the legacy header and columns; its SHA-256 is what processed-snapshot manifests
 * (current.json) record, so hashing the text verifies an edition exactly like hashing the old file did.
 *
 * Results are cached in memory per path and invalidated by the routed database's commit marker
 * (`<lock dir>/<db>.data.commit`; storagePaths.ts) or by periodic revalidation if the marker could not be
 * published. Python supplies the resolved routes and database paths.
 *
 * Tests (and any caller without the Python storage layer) can swap the backend with setDatasetBackend:
 * fileDatasetBackend reads plain CSV files at the legacy paths under the given root.
 */
import { spawn } from 'node:child_process'
import { createReadStream } from 'node:fs'
import { readFile, readdir } from 'node:fs/promises'
import { createInterface } from 'node:readline'
import { isAbsolute, relative, resolve } from 'node:path'
import { checkoutRoot } from '../checkoutRoot.ts'
import { createHash } from 'node:crypto'
import Papa from 'papaparse'
import { createReadCache } from '../../shared/lib/readCache.ts'
import { fileIdentity, fileStamp } from '../infra/fileStamp.ts'
import { python } from '../infra/pythonCli.ts'
import { PythonWorker } from '../infra/pythonWorker.ts'
import { storageReadEnvironment, databaseInputs, storageLayout } from './storagePaths.ts'

export type DatasetBackend = {
  /** Text of each root-relative path, null when not stored. */
  read(root: string, relPaths: string[], signal?: AbortSignal): Promise<Record<string, string | null>>
  /** Root-relative dataset paths under a root-relative directory prefix (ending in '/'). */
  list(root: string, prefix: string, databases?: string[], signal?: AbortSignal): Promise<string[]>
  /** Lines of one dataset, streamed (large datasets). Missing dataset: rejects with DatasetNotFoundError. */
  lines(root: string, relPath: string, signal?: AbortSignal): AsyncIterable<string>
  /** Extra change token for a path, combined with the database commit-marker stamp. */
  stamp?(root: string, relPath: string): Promise<string>
  /** Several selections at once (one process for the storage CLI); results in request order. */
  select(root: string, requests: SelectRequest[], signal?: AbortSignal): Promise<SelectResult[]>
}

/**
 * A selection of one dataset, evaluated in DuckDB (storage/select.py): the canonical CSV text reduced to the
 * selected rows and columns, exactly as filtering the full text would give.
 *  - columns: projection (columns the dataset lacks are ignored)
 *  - where: keep rows whose cell text is one of the values ('' = empty; a missing column is empty)
 *  - latest: per distinct `by` cell texts, the row with the greatest `max` text (ties: the last row)
 *  - expectSha256: the full dataset's canonical SHA-256 must equal this (manifest digest), checked in Python
 */
export type SelectRequest = {
  path: string
  columns?: string[]
  where?: Record<string, string[]>
  latest?: { by: string[]; max: string }
  expectSha256?: string
}
export type SelectResult = { text: string | null; error?: string }

/** The dataset is not the one its manifest describes. */
export class DatasetIntegrityError extends Error {}

/** A dataset that is not stored. Its message contains ENOENT like a missing file's, so callers that map missing
 * files to "unavailable" keep working. */
export class DatasetNotFoundError extends Error {
  readonly code = 'ENOENT'
  constructor(relPath: string) { super(`ENOENT: dataset not stored: ${relPath}`) }
}

const PROCESS_TIMEOUT_MS = 180_000
const datasetWorkers = new Map<string, PythonWorker>()

/** Lists have their own worker: they start without a dataframe library and never queue behind a table read. */
function datasetWorker(root: string, use: 'list' | 'read' = 'read') {
  const key = `${use}\n${root}`
  let worker = datasetWorkers.get(key)
  if (!worker) {
    const cwd = checkoutRoot
    worker = new PythonWorker({
      cwd, args: ['-m', 'backend.storage', 'serve', '--root', root],
      timeout: PROCESS_TIMEOUT_MS, idle: 60_000, env: storageReadEnvironment()
    })
    datasetWorkers.set(key, worker)
  }
  return worker
}

export function stopDatasetWorkers() {
  for (const worker of datasetWorkers.values()) worker.stop()
  datasetWorkers.clear()
}
process.once('exit', stopDatasetWorkers)

/** Buffered dataset reads share a worker. Large consumers retain a separate line iterator. */
export const cliDatasetBackend: DatasetBackend = {
  async select(root, requests, signal) {
    if (!requests.length) return []
    const payload = requests.map((r, i) => ({
      id: String(i),
      path: r.path,
      columns: r.columns,
      where: r.where,
      latest: r.latest,
      expect_sha256: r.expectSha256
    }))
    const parsed = await datasetWorker(root).request<Record<string, SelectResult>>('select', { requests: payload }, signal)
    return requests.map((_, i) => parsed[String(i)] ?? { text: null, error: 'storage select returned no result' })
  },
  async read(root, relPaths, signal) {
    if (!relPaths.length) return {}
    return datasetWorker(root).request<Record<string, string | null>>('read', { paths: relPaths }, signal)
  },
  async list(root, prefix, databases, signal) {
    return datasetWorker(root, 'list').request<string[]>('list', { prefix, databases }, signal)
  },
  async *lines(root, relPath, signal) {
    signal?.throwIfAborted()
    const cwd = checkoutRoot
    const child = spawn(python(cwd), ['-m', 'backend.storage', 'read', '--root', root, '--path', relPath],
      { cwd, stdio: ['ignore', 'pipe', 'pipe'], env: storageReadEnvironment() })
    const stop = () => child.kill('SIGKILL')
    signal?.addEventListener('abort', stop, { once: true })
    const timer = setTimeout(stop, PROCESS_TIMEOUT_MS)
    let stderr = ''
    child.stderr.setEncoding('utf8')
    child.stderr.on('data', chunk => {
      if (stderr.length < 10_000) stderr += chunk
    })
    const exited = new Promise<number | null>((ok, fail) => {
      child.on('error', fail)
      child.on('close', code => ok(code))
    })
    exited.catch(() => undefined)
    const reader = createInterface({ input: child.stdout, crlfDelay: Infinity })
    try {
      for await (const line of reader) {
        signal?.throwIfAborted()
        yield line
      }
      const code = await exited
      signal?.throwIfAborted()
      if (code === 2) throw new DatasetNotFoundError(relPath)
      if (code !== 0) throw new Error(`storage read failed: ${stderr.trim().split('\n').at(-1) || `exit ${code}`}`)
    } finally {
      clearTimeout(timer)
      signal?.removeEventListener('abort', stop)
      reader.close()
      if (child.exitCode == null && child.signalCode == null) stop()
      await exited.catch(() => undefined)
    }
  }
}

/** The selection rules of storage/select.py over CSV text (file backend; tests). */
export function selectFromText(text: string, request: SelectRequest): string {
  if (!request.where && !request.latest && !request.columns) return text      // the dataset itself, byte for byte
  const parsed = Papa.parse<Record<string, string>>(text, { header: true, skipEmptyLines: true })
  if (parsed.errors.length) throw new Error('Invalid processed CSV')
  const fields = parsed.meta.fields ?? []
  let rows = parsed.data
  for (const [column, values] of Object.entries(request.where ?? {})) rows = rows.filter(row => values.includes(row[column] ?? ''))
  if (request.latest) {
    const { by, max } = request.latest
    const chosen = new Map<string, { index: number; value: string }>()
    rows.forEach((row, index) => {
      const key = JSON.stringify(by.map(column => row[column] ?? ''))
      const previous = chosen.get(key)
      if (!previous || (row[max] ?? '') >= previous.value) chosen.set(key, { index, value: row[max] ?? '' })
    })
    const keep = new Set([...chosen.values()].map(c => c.index))
    rows = rows.filter((_, index) => keep.has(index))
  }
  const columns = request.columns ? fields.filter(f => request.columns!.includes(f)) : fields
  const out = Papa.unparse({ fields: columns, data: rows.map(row => columns.map(c => row[c] ?? '')) }, { newline: '\n' })
  return out.endsWith('\n') ? out : out + '\n'
}

async function readTextFile(root: string, path: string, signal?: AbortSignal) {
  try {
    return await readFile(resolve(root, path), { encoding: 'utf8', signal })
  } catch {
    signal?.throwIfAborted()
    return null
  }
}

/** Plain CSV files at the legacy paths under root (tests, fixtures). */
export const fileDatasetBackend: DatasetBackend = {
  async select(root, requests, signal) {
    return Promise.all(requests.map(async request => {
      const text = await readTextFile(root, request.path, signal)
      if (text == null) return { text: null }
      if (request.expectSha256 && createHash('sha256').update(text, 'utf8').digest('hex') !== request.expectSha256) {
        return { text: null, error: 'Processed snapshot integrity check failed' }
      }
      try {
        return { text: selectFromText(text, request) }
      } catch (error) {
        return { text: null, error: (error as Error).message }
      }
    }))
  },
  async read(root, relPaths, signal) {
    return Object.fromEntries(await Promise.all(relPaths.map(async p =>
      [p, await readTextFile(root, p, signal)] as const)))
  },
  async list(root, prefix, _databases, signal) {
    const out: string[] = []
    async function walk(rel: string) {
      signal?.throwIfAborted()
      const entries = await readdir(resolve(root, rel), { withFileTypes: true }).catch(() => [])
      for (const entry of entries) {
        if (entry.isDirectory()) {
          if (entry.name !== 'versions') await walk(`${rel}${entry.name}/`)
        }
        else if (entry.name.endsWith('.csv')) out.push(`${rel}${entry.name}`)
      }
    }
    await walk(prefix.endsWith('/') ? prefix : `${prefix}/`)
    return out.sort()
  },
  async *lines(root, relPath, signal) {
    signal?.throwIfAborted()
    const input = createReadStream(resolve(root, relPath), { signal })
    const opened = new Promise<void>((ok, fail) => {
      input.once('open', () => ok())
      input.once('error', fail)
    })
    try {
      await opened
    } catch {
      signal?.throwIfAborted()
      throw new DatasetNotFoundError(relPath)
    }
    const reader = createInterface({ input, crlfDelay: Infinity })
    try {
      for await (const line of reader) {
        signal?.throwIfAborted()
        yield line
      }
      signal?.throwIfAborted()
    } finally {
      reader.close()
      input.destroy()
    }
  },
  stamp: (root, relPath) => fileStamp(resolve(root, relPath))
}

let backend: DatasetBackend = cliDatasetBackend

/** Replace the dataset backend (tests); null restores the storage CLI. Clears the cache. */
export function setDatasetBackend(next: DatasetBackend | null) {
  backend = next ?? cliDatasetBackend
  textCache.clear()
  listCache.clear()
  navigationLists.clear()
  selectCache.clear()
}

// -- routing --------------------------------------------------------------------------------------------------

type Layout = Awaited<ReturnType<typeof storageLayout>>

/** Root-relative POSIX path of an absolute or root-relative path. */
export function datasetRelPath(root: string, path: string): string {
  const rel = isAbsolute(path) ? relative(root, path) : path
  return rel.split('\\').join('/').replace(/^\.\//, '')
}

/** Dataset id parts of a root-relative CSV path or directory prefix. */
function datasetParts(layout: Layout, rel: string): string[] | null {
  for (const [prefix, namespace] of Object.entries(layout.path_routes)) {
    if (!rel.startsWith(prefix)) continue
    const suffix = rel.slice(prefix.length)
    if (!suffix || suffix.endsWith('/')) {
      return [namespace, ...suffix.split('/').filter(Boolean)]
    }
    if (!/\.csv$/i.test(suffix)) return null
    const parts = suffix.slice(0, -4).split('/')
    if (parts.some(part => !part || part.startsWith('.'))) return null
    const edition = parts.indexOf('versions')
    if (edition >= 0 && parts.length === edition + 3) parts.splice(edition, 2)
    return [namespace, ...parts]
  }
  return null
}

function route(layout: Layout, parts: string[]): string | null {
  // Storage.route tries namespaced prefixes, unqualified prefixes, then the namespace.
  const prefixes = (names: string[]) => names.map((_, i) => names.slice(0, names.length - i).join('.'))
  const names = parts.join('.').split('.')
  const candidates = prefixes(names)
  if (names.length > 1 && Object.values(layout.path_routes).includes(names[0])) {
    candidates.splice(candidates.length - 1, 0, ...prefixes(names.slice(1)))
  }
  for (const candidate of candidates) {
    if (Object.hasOwn(layout.routes, candidate)) return layout.routes[candidate]
  }
  return null
}

/** Database holding a dataset path or directory prefix. */
export async function datasetDatabase(root: string, path: string): Promise<string | null> {
  const layout = await storageLayout(root)
  const parts = datasetParts(layout, datasetRelPath(root, path))
  return parts && route(layout, parts)
}

/** The routed database's files, or all configured databases if the route is unknown. */
export async function datasetInputs(root: string, path: string): Promise<string[]> {
  const database = await datasetDatabase(root, path)
  return database ? databaseInputs(root, database) : databaseInputs(root)
}

/** Cache token for a dataset, based on the commit marker and database file stamps. */
export async function datasetStamp(root: string, path: string): Promise<string> {
  const rel = datasetRelPath(root, path)
  if (backend === fileDatasetBackend) return fileStamp(resolve(root, rel))
  const stamps = await Promise.all((await datasetInputs(root, rel)).map(fileStamp))
  if (backend.stamp) stamps.push(await backend.stamp(root, rel))
  return stamps.join('|')
}

// -- reads ----------------------------------------------------------------------------------------------------

const textCache = createReadCache<string | null>({ maxEntries: 128 })
const listCache = createReadCache<string[]>({ maxEntries: 128 })
const selectCache = createReadCache<string | null>({ maxEntries: 256 })

// Coalesce nearby reads after stamp/manifest lookups. Each item has its own consumers.
// A worker batch can stop once all of its items have lost their consumers.
function batchReads<T, R>(load: (root: string, items: T[], signal: AbortSignal) => Promise<R[]>) {
  type Item = { value: T; signal: AbortSignal; resolve: (value: R) => void; reject: (error: unknown) => void }
  const queued = new Map<string, Item[]>()

  async function run(root: string, batch: Item[]) {
    const items = batch.filter(item => {
      if (!item.signal.aborted) return true
      item.reject(item.signal.reason)
      return false
    })
    if (!items.length) return
    const controller = new AbortController()
    let remaining = items.length
    const abort = () => {
      if (--remaining === 0) controller.abort()
    }
    for (const item of items) item.signal.addEventListener('abort', abort, { once: true })
    try {
      const results = await load(root, items.map(item => item.value), controller.signal)
      items.forEach((item, index) => item.resolve(results[index]))
    } catch (error) {
      for (const item of items) item.reject(error)
    } finally {
      for (const item of items) item.signal.removeEventListener('abort', abort)
    }
  }

  return (root: string, value: T, signal: AbortSignal) => new Promise<R>((resolve, reject) => {
    let queue = queued.get(root)
    if (!queue) {
      queue = []
      const batch = queue
      queued.set(root, batch)
      setTimeout(() => {
        queued.delete(root)
        void run(root, batch)
      }, 3)
    }
    queue.push({ value, signal, resolve, reject })
  })
}

const readText = batchReads<string, string | null>(async (root, paths, signal) => {
  const values = await backend.read(root, paths, signal)
  return paths.map(path => values[path] ?? null)
})
const readSelection = batchReads<SelectRequest, SelectResult>((root, requests, signal) =>
  backend.select(root, requests, signal))

/** Canonical CSV text of several datasets (null when not stored), batching uncached inputs. */
export async function readDatasetTexts(root: string, paths: string[], { cache = true, signal }: { cache?: boolean; signal?: AbortSignal } = {}):
  Promise<Record<string, string | null>> {
  signal?.throwIfAborted()
  const rels = [...new Set(paths.map(p => datasetRelPath(root, p)))]
  const out: Record<string, string | null> = {}
  if (cache) {
    // All stamps first, so one request's misses always share a batch.
    const stamps = await Promise.all(rels.map(rel => datasetStamp(root, rel)))
    await Promise.all(rels.map(async (rel, index) => {
      out[rel] = await textCache(JSON.stringify([root, rel, stamps[index]]), shared => readText(root, rel, shared), signal)
    }))
  } else {
    Object.assign(out, await backend.read(root, rels, signal))
  }
  for (const path of paths) out[path] = out[datasetRelPath(root, path)] ?? null
  return out
}

/** Canonical CSV text of one dataset; rejects with DatasetNotFoundError when not stored. */
export async function readDatasetText(root: string, path: string, options: { cache?: boolean; signal?: AbortSignal } = {}): Promise<string> {
  const text = (await readDatasetTexts(root, [path], options))[path]
  if (text == null) throw new DatasetNotFoundError(datasetRelPath(root, path))
  return text
}

/** Canonical CSV text of one dataset, or null when not stored. */
export async function readDatasetTextOrNull(root: string, path: string, signal?: AbortSignal): Promise<string | null> {
  return (await readDatasetTexts(root, [path], { signal }))[path] ?? null
}

export async function datasetExists(root: string, path: string): Promise<boolean> {
  return (await readDatasetTextOrNull(root, path)) != null
}

/** Lines of one (large) dataset, streamed and not cached. Rejects with DatasetNotFoundError when not stored. */
export function datasetLines(root: string, path: string, signal?: AbortSignal): AsyncIterable<string> {
  return backend.lines(root, datasetRelPath(root, path), signal)
}

/** Root-relative dataset paths under a directory (`data/clean/eia/`): the replacement for readdir of *.csv. */
export async function listDatasets(root: string, prefix: string, databases?: string[], signal?: AbortSignal): Promise<string[]> {
  const rel = datasetRelPath(root, prefix).replace(/\/?$/, '/')
  const files = backend === fileDatasetBackend ? [] : await databaseInputs(root, ...(databases ?? []))
  const stamps = await Promise.all(files.map(fileStamp))
  if (backend.stamp) stamps.push(await backend.stamp(root, rel))
  const stamp = stamps.join('|')
  return listCache(JSON.stringify([root, rel, databases, stamp]), shared => backend.list(root, rel, databases, shared), signal)
}

/** Resolve every database that may hold a dataset in the given directories or tables. An
 * undefined result requests a full scan when a directory cannot be narrowed. */
async function directoryDatabases(root: string, prefixes: string[]): Promise<string[] | undefined> {
  const layout = await storageLayout(root)
  const databases = new Set<string>()
  for (const prefix of prefixes) {
    if (prefix.endsWith('.csv')) {
      const database = await datasetDatabase(root, prefix)
      if (!database) return
      databases.add(database)
      continue
    }
    const rel = datasetRelPath(root, prefix).replace(/\/?$/, '/')
    // A replacement layout can define a more specific path namespace inside this directory.
    if (Object.keys(layout.path_routes).some(path => path !== rel && path.startsWith(rel))) return
    const parts = datasetParts(layout, rel)
    const database = parts && route(layout, parts)
    if (!parts || parts.length < 2 || !database) return
    databases.add(database)
    // More-specific routes can move an individual dataset to another database.
    const names = [parts.join('.'), parts.slice(1).join('.')]
    for (const [key, destination] of Object.entries(layout.routes)) {
      if (names.some(name => key.startsWith(`${name}.`))) databases.add(destination)
    }
  }
  return databases.size ? [...databases].sort() : undefined
}

/** Commit-marker and database files for caches that depend on a group of tabular inputs. */
export async function datasetDirectoryInputs(root: string, ...prefixes: string[]): Promise<string[]> {
  const names = await directoryDatabases(root, prefixes)
  return databaseInputs(root, ...(names ?? []))
}

const navigationLists = new Map<string, { identity: string; paths: string[] }>()

/** Dataset paths of one database. After the marker's revalidation window ends, the list of the same commit is
 * served while the database is checked for a commit whose marker was lost. */
async function navigationList(root: string, database: string, signal?: AbortSignal): Promise<string[]> {
  const key = JSON.stringify([root, database])
  const identity = (await Promise.all((await databaseInputs(root, database)).map(fileIdentity))).join('|')
  const previous = navigationLists.get(key)
  const published = previous?.identity === identity ? previous.paths : null
  const current = listDatasets(root, 'data/', [database], published ? undefined : signal).then(paths => {
    navigationLists.set(key, { identity, paths })
    return paths
  })
  if (!published) return current
  current.catch(() => undefined)
  return published
}

/** Navigation only lists a few directory trees and tables. Unrelated databases never have to open on page load,
 * and a commit to one database does not reopen the others. */
export async function listNavigationDatasets(root: string, prefixes: string[], signal?: AbortSignal): Promise<string[]> {
  const names = backend === cliDatasetBackend ? await directoryDatabases(root, prefixes) : undefined
  if (!names) return listDatasets(root, 'data/', undefined, signal)
  return (await Promise.all(names.map(name => navigationList(root, name, signal)))).flat().sort()
}

// -- selections -------------------------------------------------------------------------------------------------

/** Text of each selection (null when the dataset is not stored); rejects with DatasetIntegrityError when a dataset
 * does not match its expected digest. Cached per selection with the database input stamp. */
export async function selectDatasets(root: string, requests: SelectRequest[], signal?: AbortSignal): Promise<Array<string | null>> {
  signal?.throwIfAborted()
  return Promise.all(requests.map(async request => {
    const normalized = { ...request, path: datasetRelPath(root, request.path) }
    const stamp = await datasetStamp(root, normalized.path)
    return selectCache(JSON.stringify([root, normalized, stamp]), async shared => {
      const result = await readSelection(root, normalized, shared)
      if (result.error) throw new DatasetIntegrityError(result.error)
      return result.text
    }, signal)
  }))
}

/** Text of one selection; rejects with DatasetNotFoundError when the dataset is not stored. */
export async function selectDataset(root: string, request: SelectRequest, signal?: AbortSignal): Promise<string> {
  const [text] = await selectDatasets(root, [request], signal)
  if (text == null) throw new DatasetNotFoundError(datasetRelPath(root, request.path))
  return text
}
