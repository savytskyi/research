import assert from 'node:assert/strict'
import { spawnSync } from 'node:child_process'
import { mkdir, mkdtemp, rm } from 'node:fs/promises'
import { createServer as createHttpServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { createServer } from 'vite'
import { checkoutRoot } from '../server/checkoutRoot.ts'
import { python } from '../server/infra/pythonCli.ts'
import type { loadNormalizedCot } from '../server/catalog/catalogData.ts'

test('the COT API serves synthetic collections and revisions after storage migration', async t => {
  const root = await mkdtemp(join(tmpdir(), 'cot-publication-'))
  process.env.SR_RUNTIME_ROOT = root
  const vite = await createServer({
    configFile: false,
    server: { middlewareMode: true },
    optimizeDeps: { noDiscovery: true },
    logLevel: 'silent'
  })
  const { createLocalApi } = await vite.ssrLoadModule('/server/localApi.ts') as typeof import('../server/localApi.ts')
  const { stopDatasetWorkers } = await vite.ssrLoadModule('/server/storage/datasets.ts') as typeof import('../server/storage/datasets.ts')
  const api = createLocalApi(join(checkoutRoot, 'frontend'), '/', 'dev')
  const server = createHttpServer((req, res) => {
    void api.handle(req, res, () => res.writeHead(404).end())
  })
  t.after(async () => {
    server.closeAllConnections()
    await new Promise<void>(resolve => server.close(() => resolve()))
    stopDatasetWorkers()
    await vite.close()
    delete process.env.SR_RUNTIME_ROOT
    await rm(root, { force: true, recursive: true })
  })
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
  const address = server.address()
  assert(address && typeof address !== 'string')
  // Synchronous fixture publication can outlast the HTTP server's keep-alive timeout.
  const request = (path: string) => fetch(`http://127.0.0.1:${address.port}/api/${path}`, {
    headers: { connection: 'close' },
  })
  const chart = async () => {
    const response = await request('cot/wti_fo')
    const body = await response.json()
    assert.equal(response.status, 200, JSON.stringify(body))
    return body as Awaited<ReturnType<typeof loadNormalizedCot>>
  }
  const run = (...args: string[]) => spawnSync(
    python(checkoutRoot), args, { cwd: checkoutRoot, encoding: 'utf8' }
  )
  const publish = (attempt: string) => run('tests/cot_publish_fixture.py', root, attempt)

  const unmigrated = await request('cot/wti_fo')
  assert.equal(unmigrated.status, 500)
  assert.deepEqual(await unmigrated.json(), { error: 'The API could not complete the request' })
  // The watchdog checks whether the server is alive. Storage readiness belongs to the data request.
  assert.equal((await request('health')).status, 200)

  await mkdir(join(root, 'data', 'backups'), { recursive: true })
  const migration = run('-m', 'backend.storage', 'migrate', '--root', root)
  assert.equal(migration.status, 0, migration.stderr || String(migration.error))
  const empty = await request('cot/wti_fo')
  assert.equal(empty.status, 503)
  assert.deepEqual(await empty.json(), { error: 'Data has not been published yet', not_published: true })

  const initial = publish('initial')
  assert.equal(initial.status, 0, initial.stderr || String(initial.error))
  const before = await chart()
  assert.equal(before.meta.report, 'futures_options_combined')
  const values = (data: typeof before) => data.points.map(point => [point.date, point.openInterest, point.managedNet])
  assert.deepEqual(values(before), [['2016-12-27', 1300, 200], ['2026-11-03', 1400, 200]])

  const invalid = publish('invalid')
  assert.equal(invalid.status, 1, invalid.stderr)
  assert.match(invalid.stderr, /refusing to publish a possibly swapped report/)
  assert.deepEqual(await chart(), before)

  const retry = publish('retry')
  assert.equal(retry.status, 0, retry.stderr || String(retry.error))
  const after = await chart()
  assert.deepEqual(values(after), [['2016-12-27', 1300, 200], ['2026-11-03', 1500, 250]])
  assert.equal(after.points[0].revisionFirstSeenAt, before.points[0].revisionFirstSeenAt)
  assert.equal(after.points[1].downloadedAt, '2026-11-06T21:00:00Z')
  assert.equal(after.points[1].reportFirstSeenDate, '2026-11-06')
  assert.equal(after.points[1].availableDate, '2026-11-10')
  assert.equal(after.points[1].revisionFirstSeenAt, '2026-11-10T21:00:00Z')

  const transition = publish('transition')
  assert.equal(transition.status, 0, transition.stderr)
  const native = await chart()
  assert.equal(native.points.at(-1)?.scheduledReleaseAt, '2026-12-18T20:30:00.000Z')
  assert.equal(native.points.at(-1)?.managedNetReportChange, 4)
  assert.equal(native.points.at(-1)?.managedNetChange, 15)
  assert.equal(native.points.at(-2)?.managedNetChange, null)
  const weekly = await (await request('cot/wti_fo?resolution=weekly')).json() as typeof native
  assert.deepEqual(weekly.points.slice(-2).map(p => p.date), ['2026-12-08', '2026-12-16'])
  assert.deepEqual(await chart(), native)
  assert.equal((await request('cot/wti_fo?resolution=monthly')).status, 400)
})
