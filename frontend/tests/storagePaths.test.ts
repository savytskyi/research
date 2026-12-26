import assert from 'node:assert/strict'
import { mkdtemp, mkdir, readFile, realpath, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test, type TestContext } from 'node:test'
import { checkoutRoot } from '../server/checkoutRoot.ts'
import { commitMarker, databaseInputs } from '../server/storage/storagePaths.ts'
import { datasetDatabase } from '../server/storage/datasets.ts'

async function fixture(t: TestContext) {
  const root = await realpath(await mkdtemp(join(tmpdir(), 'storage-layout-')))
  t.after(() => rm(root, { recursive: true, force: true }))
  const saved = { ...process.env }
  t.after(() => {
    process.env = saved
  })
  return root
}

test('storage layout uses environment overrides only for the configured application root', async t => {
  const root = await fixture(t)
  const other = join(root, 'other')
  Object.assign(process.env, {
    OIL_STORAGE_ROOT: root,
    OIL_STORAGE_DIR: 'external/db',
    OIL_STORAGE_DB_OPTIONS: 'legacy/options.duckdb',
    OIL_STORAGE_LOCK_DIR: 'locks',
    OIL_STORAGE_ROUTE_EIA: 'trade',
    SR_STORAGE_DB_OPTIONS: 'ssd/options.duckdb',
    SR_STORAGE_ROUTE_EIA: ' physical ',
  })
  assert.deepEqual(await databaseInputs(root, 'options', 'research'), [
    join(root, 'locks/options.data.commit'), join(root, 'ssd/options.duckdb'),
    join(root, 'locks/research.data.commit'), join(root, 'external/db/research.duckdb'),
  ])
  assert.equal(await datasetDatabase(root, 'data/clean/eia/wti.csv'), 'physical')
  assert.deepEqual(await databaseInputs(other, 'options'), [
    join(other, 'state/storage/locks/options.data.commit'), join(other, 'data/db/options.duckdb'),
  ])
  assert.equal(await datasetDatabase(other, 'data/clean/eia/wti.csv'), 'fundamentals')
})

test('separate runtime root uses its own layout and an empty SR override masks the legacy setting', async t => {
  const root = await fixture(t)
  const layout = JSON.parse(await readFile(join(checkoutRoot, 'config/storage.json'), 'utf8'))
  layout.databases.trade.file = 'historical-trade.duckdb'
  layout.routes.eia = 'trade'
  await mkdir(join(root, 'config'))
  await writeFile(join(root, 'config/storage.json'), JSON.stringify(layout))
  Object.assign(process.env, { SR_RUNTIME_ROOT: root, OIL_STORAGE_ROUTE_EIA: 'physical', SR_STORAGE_ROUTE_EIA: '' })

  assert.equal(await datasetDatabase(root, 'data/clean/eia/wti.csv'), 'trade')
  assert.deepEqual(await databaseInputs(root, 'trade'), [
    join(root, 'state/storage/locks/trade.data.commit'), join(root, 'data/db/historical-trade.duckdb'),
  ])
})

test('host-style layout keeps the archive database paths and a per-database SSD path', async t => {
  const root = await fixture(t)
  const layout = JSON.parse(await readFile(join(checkoutRoot, 'config/storage.json'), 'utf8'))
  layout.production = { root, storage_dir: 'external/db', database_paths: { options: 'ssd/options.duckdb' } }
  await writeFile(join(root, 'layout.json'), JSON.stringify(layout))
  Object.assign(process.env, { SR_STORAGE_ROOT: root, SR_STORAGE_CONFIG: 'layout.json', SR_STORAGE_PRODUCTION_READONLY: '1' })
  assert.deepEqual(await databaseInputs(root, 'options', 'positioning'), [
    join(root, 'state/storage/locks/options.data.commit'), join(root, 'ssd/options.duckdb'),
    join(root, 'state/storage/locks/positioning.data.commit'), join(root, 'external/db/positioning.duckdb'),
  ])
})

test('invalid overrides fail instead of silently monitoring the default database', async t => {
  const root = await fixture(t)
  Object.assign(process.env, { SR_STORAGE_ROOT: root, SR_STORAGE_ROUTE_EIA: 'unknown' })
  await assert.rejects(commitMarker(root, 'trade'), /points at unknown database/)
  process.env.SR_STORAGE_ROUTE_EIA = 'trade'
  assert.equal(await commitMarker(root, 'trade'), join(root, 'state/storage/locks/trade.data.commit'))
})
