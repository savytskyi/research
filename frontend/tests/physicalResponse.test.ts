import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { mkdir, mkdtemp, realpath, rm, writeFile } from 'node:fs/promises'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { dirname, join } from 'node:path'
import { test } from 'node:test'
import Papa from 'papaparse'
import { createServer as createViteServer } from 'vite'
import type { PhysicalResponse, PhysicalRow } from '../shared/types/physical.ts'

test('unchanged physical data answer 304, shared reads run once and unreadable tables are retried', async t => {
  const root = await realpath(await mkdtemp(join(tmpdir(), 'physical-response-')))
  t.after(() => rm(root, { recursive: true, force: true }))
  const save = async (path: string, text: string) => {
    await mkdir(dirname(join(root, path)), { recursive: true })
    await writeFile(join(root, path), text)
  }
  const publish = async (edition: string, tables: Record<string, PhysicalRow[]>) => {
    const files: Record<string, { path: string; sha256: string }> = {}
    for (const [name, rows] of Object.entries(tables)) {
      const text = Papa.unparse(rows)
      const path = `data/clean/firms/versions/${edition}/${name}.csv`
      await save(path, text)
      files[name] = { path, sha256: createHash('sha256').update(text).digest('hex') }
    }
    await save('data/clean/firms/current.json', JSON.stringify({ files }))
  }
  const comparison = (as_of_at: string) => ({
    source: 'firms', product: 'VIIRS', roi_id: 'yanbu', roi_sha256: 'geometry', source_record_id: '', as_of_at,
    evidence_revision_ids_json: '["r1","r2"]', difference: '1.5'
  })
  const tables = (as_of_at: string) => ({
    display_observations: [{ revision_id: 'heat', observed_at: as_of_at }],
    display_coverage: [{ source: 'firms', roi_id: 'yanbu', date: '2026-12-20' }],
    display_indicators: [comparison(as_of_at)]
  })
  await publish('one', tables('2026-12-23'))

  const vite = await createViteServer({
    configFile: false, server: { middlewareMode: true }, optimizeDeps: { noDiscovery: true }, logLevel: 'silent',
  })
  const load = <T>(path: string) => vite.ssrLoadModule(path) as Promise<T>
  const { createLocalApi } = await load<typeof import('../server/localApi.ts')>('/server/localApi.ts')
  const { fileDatasetBackend, setDatasetBackend } = await load<typeof import('../server/storage/datasets.ts')>('/server/storage/datasets.ts')
  let selected: string[] = []
  setDatasetBackend({
    ...fileDatasetBackend,
    select(from, requests, signal) {
      selected.push(...requests.map(request => request.path).filter(path => path.includes('firms')))
      return fileDatasetBackend.select(from, requests, signal)
    }
  })
  const api = createLocalApi(join(root, 'frontend'), '/', 'preview')
  const server = createServer((req, res) => void api.handle(req, res, () => res.end()))
  t.after(async () => {
    server.closeAllConnections()
    await new Promise<void>(resolve => server.close(() => resolve()))
    await vite.close()
  })
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
  const address = server.address()
  assert(address && typeof address !== 'string')
  const get = (path = '', tag?: string | null) => fetch(`http://127.0.0.1:${address.port}/api/physical${path}`,
    { headers: tag ? { 'If-None-Match': tag } : {} })
  const body = async (response: Response) => {
    assert.equal(response.status, 200)
    return await response.json() as PhysicalResponse
  }

  const [first, ...others] = await Promise.all([get(), get(), get()])
  assert.equal(selected.length, 3)
  const tag = first.headers.get('ETag')
  assert.ok(tag && first.headers.get('Date'))
  assert.equal(first.headers.get('Cache-Control'), 'private, no-cache')
  const data = await body(first)
  for (const other of others) assert.deepEqual(await body(other), data)

  const unchanged = await get('', tag)
  assert.equal(unchanged.status, 304)
  assert.ok(unchanged.headers.get('Date'))
  assert.equal(await unchanged.text(), '')
  assert.equal(selected.length, 3)

  // References travel only with the one comparison that is opened.
  const { evidence_revision_ids_json: references, ...shown } = comparison('2026-12-23')
  assert.deepEqual(data.satelliteIndicators, [shown])
  const details = (row: PhysicalRow) => get(`/satellite-comparison?${new URLSearchParams(row)}`)
  assert.deepEqual(await (await details(shown)).json(), { ...shown, evidence_revision_ids_json: references })
  assert.equal((await details({ ...shown, source: '../firms' })).status, 400)

  // Collector health is part of the response, so a new poll replaces the tag without reading tables again.
  await save('state/firms_health.json', JSON.stringify({ poll_status: 'ok' }))
  const polled = await get('', tag)
  assert.equal((await body(polled)).satelliteEvidence!.firms.health.poll_status, 'ok')
  assert.notEqual(polled.headers.get('ETag'), tag)
  assert.equal(selected.length, 3)

  // An edition whose table cannot be read is reported, never tagged, and read again with the same manifest.
  await publish('two', tables('2026-12-24'))
  const lost = 'data/clean/firms/versions/two/display_indicators.csv'
  await rm(join(root, lost))
  const failed = await get('', polled.headers.get('ETag'))
  assert.equal(failed.headers.get('ETag'), null)
  assert.equal(failed.headers.get('Cache-Control'), 'no-store')
  assert.equal((await body(failed)).satelliteEvidence!.firms.error, 'Processed dataset unavailable')
  await save(lost, Papa.unparse(tables('2026-12-24').display_indicators))
  selected = []
  const recovered = await get('', polled.headers.get('ETag'))
  assert.ok(recovered.headers.get('ETag'))
  assert.equal((await body(recovered)).satelliteIndicators![0].as_of_at, '2026-12-24')
  assert.deepEqual(selected, [lost])
  assert.equal((await details(shown)).status, 404)
})
