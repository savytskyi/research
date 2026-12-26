import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdir, mkdtemp, rm, utimes, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import {
  datasetDatabase, datasetExists, datasetLines, datasetStamp, fileDatasetBackend, listDatasets, readDatasetText,
  readDatasetTexts, setDatasetBackend, type DatasetBackend
} from '../server/storage/datasets.ts'

test('dataset paths route to their database like storage.engine.Storage.route', async () => {
  const root = '/nonexistent-root'
  assert.equal(await datasetDatabase(root, 'data/clean/eia/pricing_wti_spot.csv'), 'fundamentals')
  assert.equal(await datasetDatabase(root, `${root}/data/clean/cftc/cftc_disaggregated_all.csv`), 'positioning')
  assert.equal(await datasetDatabase(root, 'data/clean/jodi/crude_exports_kbd.csv'), 'fundamentals')
  assert.equal(await datasetDatabase(root, 'data/clean/nga/versions/abc123/warnings.csv'), 'physical')
  assert.equal(await datasetDatabase(root, 'data/derived/infrastructure_status_daily.csv'), 'physical')
  assert.equal(await datasetDatabase(root, 'data/model/oil_monthly_features.csv'), 'fundamentals')
  assert.equal(await datasetDatabase(root, 'data/clean/eia/'), 'fundamentals')
  assert.equal(await datasetDatabase(root, 'reports/data_quality_latest.csv'), null)
})

test('reads are batched, cached, and re-read only after the routed database commits', async () => {
  const root = await mkdtemp(join(tmpdir(), 'datasets-test-'))
  const calls: string[][] = []
  const store: Record<string, string> = { 'data/clean/eia/a.csv': 'period,value\n2026-01-02,1\n', 'data/clean/cftc/cl_nymex.csv': 'x\n1\n' }
  const backend: DatasetBackend = {
    ...fileDatasetBackend,
    async read(_root, paths) {
      calls.push(paths)
      return Object.fromEntries(paths.map(p => [p, store[p] ?? null]))
    },
    async list(_root, prefix) { return Object.keys(store).filter(p => p.startsWith(prefix)) },
    async *lines(_root, path) { yield* (store[path] ?? '').split('\n') }
  }
  setDatasetBackend(backend)
  try {
    const texts = await readDatasetTexts(root, ['data/clean/eia/a.csv', 'data/clean/cftc/cl_nymex.csv', 'data/clean/eia/missing.csv'])
    assert.equal(calls.length, 1, 'one backend call (one CLI process) for the batch')
    assert.equal(texts['data/clean/eia/a.csv'], store['data/clean/eia/a.csv'])
    assert.equal(texts['data/clean/eia/missing.csv'], null)
    assert.equal(await readDatasetText(root, join(root, 'data/clean/eia/a.csv')), store['data/clean/eia/a.csv'])
    assert.equal(calls.length, 1, 'absolute spelling hits the cache')
    await assert.rejects(readDatasetText(root, 'data/clean/eia/missing.csv'), /ENOENT/)
    assert.equal(await datasetExists(root, 'data/clean/cftc/cl_nymex.csv'), true)
    const before = await datasetStamp(root, 'data/clean/eia/a.csv')
    // A committed write to fundamentals touches its marker: only fundamentals datasets are read again.
    const locks = join(root, 'state/storage/locks')
    await mkdir(locks, { recursive: true })
    await writeFile(join(locks, 'fundamentals.data.commit'), '')
    await utimes(join(locks, 'fundamentals.data.commit'), new Date(), new Date(Date.now() + 5_000))
    assert.notEqual(await datasetStamp(root, 'data/clean/eia/a.csv'), before)
    store['data/clean/eia/a.csv'] = 'period,value\n2026-01-02,2\n'
    calls.length = 0
    const again = await readDatasetTexts(root, ['data/clean/eia/a.csv', 'data/clean/cftc/cl_nymex.csv'])
    assert.deepEqual(calls, [['data/clean/eia/a.csv']])
    assert.equal(again['data/clean/eia/a.csv'], 'period,value\n2026-01-02,2\n')
    assert.deepEqual(await listDatasets(root, 'data/clean/eia/'), ['data/clean/eia/a.csv'])
    const lines: string[] = []
    for await (const line of datasetLines(root, 'data/clean/cftc/cl_nymex.csv')) lines.push(line)
    assert.deepEqual(lines, ['x', '1', ''])
  } finally {
    setDatasetBackend(null)
    await rm(root, { recursive: true, force: true })
  }
})

test('the file backend serves plain CSV fixtures and stamps them by mtime', async () => {
  const root = await mkdtemp(join(tmpdir(), 'datasets-files-'))
  setDatasetBackend(fileDatasetBackend)
  try {
    await mkdir(join(root, 'data/clean/jodi/versions/g1'), { recursive: true })
    await writeFile(join(root, 'data/clean/jodi/crude_exports_kbd.csv'), 'a\n1\n')
    await writeFile(join(root, 'data/clean/jodi/versions/g1/old.csv'), 'a\n0\n')
    assert.equal(await readDatasetText(root, 'data/clean/jodi/crude_exports_kbd.csv'), 'a\n1\n')
    assert.deepEqual(await listDatasets(root, 'data/clean/jodi/'), ['data/clean/jodi/crude_exports_kbd.csv'])
    await writeFile(join(root, 'data/clean/jodi/crude_exports_kbd.csv'), 'a\n22\n')
    assert.equal(await readDatasetText(root, 'data/clean/jodi/crude_exports_kbd.csv'), 'a\n22\n')
    await assert.rejects(async () => {
      for await (const line of datasetLines(root, 'data/clean/jodi/none.csv')) void line
    }, /ENOENT/)
  } finally {
    setDatasetBackend(null)
    await rm(root, { recursive: true, force: true })
  }
})

test('a batched dataset read keeps running while another requested path is needed', async () => {
  const entered = Promise.withResolvers<{ paths: string[]; signal?: AbortSignal }>()
  const answer = Promise.withResolvers<Record<string, string>>()
  const stamped = Promise.withResolvers<void>()
  let stamps = 0
  setDatasetBackend({
    ...fileDatasetBackend,
    // These reads must reach the same batch. Release both only after the
    // asynchronous cache-key lookups have arrived.
    async stamp() {
      if (++stamps === 2) stamped.resolve()
      await stamped.promise
      return 'fixture'
    },
    async read(_root, paths, signal) {
      entered.resolve({ paths, signal })
      return answer.promise
    },
  })
  try {
    const a = new AbortController()
    const b = new AbortController()
    const first = assert.rejects(readDatasetText('/unused', 'a', { signal: a.signal }), { name: 'AbortError' })
    const second = readDatasetText('/unused', 'b', { signal: b.signal })
    const { paths, signal } = await entered.promise
    assert.deepEqual([...paths].sort(), ['a', 'b'])
    a.abort()
    await first
    assert.equal(signal?.aborted, false)
    answer.resolve({ a: 'x', b: 'y' })
    assert.equal(await second, 'y')
  } finally {
    setDatasetBackend(null)
  }
})
