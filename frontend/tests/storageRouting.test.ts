import assert from 'node:assert/strict'
import { access, copyFile, mkdir, mkdtemp, readFile, realpath, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test, type TestContext } from 'node:test'
import { checkoutRoot } from '../server/checkoutRoot.ts'
import { loadSeasonality } from '../server/markets/seasonality.ts'
import { pythonCli } from '../server/infra/pythonCli.ts'
import {
  datasetDatabase, datasetStamp, listDatasets, listNavigationDatasets, readDatasetText, readDatasetTextOrNull,
  selectDataset, stopDatasetWorkers,
} from '../server/storage/datasets.ts'

const runPython = pythonCli('Storage fixture', { maxBuffer: 1024 * 1024, timeout: 0 })

async function fixture(t: TestContext) {
  const root = await realpath(await mkdtemp(join(tmpdir(), 'storage-routing-')))
  const saved = { ...process.env }
  t.after(async () => {
    stopDatasetWorkers()
    for (const key of Object.keys(process.env)) {
      if (!Object.hasOwn(saved, key)) delete process.env[key]
    }
    Object.assign(process.env, saved)
    await rm(root, { recursive: true, force: true })
  })
  return root
}

async function migrate(root: string, ...databases: string[]) {
  await runPython(['-c', `
import sys
from backend.storage import for_root
storage = for_root(sys.argv[1])
for name in sys.argv[2:]:
    storage.database(name).migrate()
`, root, ...databases], checkoutRoot)
}

async function writeDataset(root: string, path: string, value: number) {
  return runPython(['-c', `
import sys
from pathlib import Path
from backend.storage.path_io import atomic_write_bytes
atomic_write_bytes(Path(sys.argv[1]), f"observation_date,value\\n2026-01-02,{sys.argv[2]}\\n".encode())
`, join(root, path), String(value)], checkoutRoot)
}

const eia = 'data/clean/eia/'
const wti = eia + 'pricing_wti_m1.csv'

test('end to end: legacy EIA override drives discovery, cached reads, selections and seasonality', async t => {
  const root = await fixture(t)
  Object.assign(process.env, { SR_RUNTIME_ROOT: root, OIL_STORAGE_ROUTE_EIA: 'trade' })
  await mkdir(join(root, 'config'))
  await copyFile(join(checkoutRoot, 'config/fred_series.json'), join(root, 'config/fred_series.json'))
  const { loadCatalog } = await import('../server/catalog/catalogData.ts')
  await migrate(root, 'trade')
  const select = { path: wti, columns: ['value'] }
  let loads = 0
  const run = async () => JSON.stringify({ ok: true, data: ++loads })
  await writeDataset(root, wti, 71)
  await access(join(root, 'data/db/trade.duckdb'))
  await assert.rejects(access(join(root, 'data/db/fundamentals.duckdb')), { code: 'ENOENT' })
  assert.equal(await datasetDatabase(root, wti), 'trade')
  assert.match(await readDatasetText(root, wti), /2026-01-02,71/)
  assert.equal(await selectDataset(root, select), 'value\n71\n')
  assert.deepEqual((await loadCatalog()).groups.eia, ['pricing_wti_m1.csv'])
  assert.deepEqual(await listNavigationDatasets(root, [eia]), [wti])
  assert.deepEqual(await listDatasets(root, eia), [wti])
  assert.equal(await loadSeasonality(root, null, run), 1)
  assert.equal(await loadSeasonality(root, null, run), 1)

  const next = eia + 'pricing_wti_m2.csv'
  assert.equal(await readDatasetTextOrNull(root, next), null)
  const before = await datasetStamp(root, wti)
  await writeDataset(root, wti, 72)
  await writeDataset(root, next, 73)
  assert.notEqual(await datasetStamp(root, wti), before)
  assert.match(await readDatasetText(root, wti), /2026-01-02,72/)
  assert.equal(await selectDataset(root, select), 'value\n72\n')
  assert.match(await readDatasetText(root, next), /2026-01-02,73/)
  assert.deepEqual((await loadCatalog()).groups.eia, ['pricing_wti_m1.csv', 'pricing_wti_m2.csv'])
  assert.deepEqual(await listNavigationDatasets(root, [eia]), [wti, next])
  assert.deepEqual(await listDatasets(root, eia), [wti, next])
  assert.equal(await loadSeasonality(root, null, run), 2)
})

test('end to end: replacement layout and namespaced routes discover datasets across databases', async t => {
  const root = await fixture(t)
  const layout = JSON.parse(await readFile(join(checkoutRoot, 'config/storage.json'), 'utf8'))
  layout.databases.eia_archive = { file: 'observations.duckdb' }
  layout.routes['clean.eia.pricing_wti_m1'] = 'eia_archive'
  layout.routes['clean.eia.archived'] = 'eia_archive'
  layout.routes['eia.special'] = 'physical'
  await writeFile(join(root, 'storage.json'), JSON.stringify(layout))
  await mkdir(join(root, 'ssd'))
  await writeFile(join(root, 'ssd/.oil-storage'), '')
  Object.assign(process.env, {
    SR_STORAGE_ROOT: root,
    OIL_STORAGE_CONFIG: 'storage.json',
    OIL_STORAGE_ROUTE_EIA: 'trade',
    SR_STORAGE_ROUTE_EIA: 'fundamentals',
    'SR_STORAGE_ROUTE_EIA.SPECIAL': 'research',
    SR_STORAGE_DB_EIA_ARCHIVE: 'ssd/observations.duckdb',
    SR_STORAGE_LOCK_DIR: 'custom-locks',
  })
  await migrate(root, 'fundamentals', 'eia_archive', 'research')
  const regular = eia + 'regular.csv'
  const special = eia + 'special.daily.csv'
  const edition = eia + 'versions/v1/archived.csv'
  await writeDataset(root, regular, 11)
  assert.deepEqual(await listNavigationDatasets(root, [eia]), [regular])
  assert.deepEqual(await listDatasets(root, eia), [regular])

  await writeDataset(root, wti, 12)
  await writeDataset(root, special, 13)
  await writeDataset(root, edition, 10)
  await access(join(root, 'ssd/observations.duckdb'))
  await access(join(root, 'custom-locks/eia_archive.data.commit'))
  assert.equal(await datasetDatabase(root, regular), 'fundamentals')
  assert.equal(await datasetDatabase(root, wti), 'eia_archive')
  assert.equal(await datasetDatabase(root, edition), 'eia_archive')
  assert.equal(await datasetDatabase(root, special), 'research')
  assert.match(await readDatasetText(root, edition), /2026-01-02,10/)
  assert.deepEqual(await listNavigationDatasets(root, [eia]), [wti, regular, special])
  assert.deepEqual(await listDatasets(root, eia), [wti, regular, special])
})
