import assert from 'node:assert/strict'
import { spawn } from 'node:child_process'
import { copyFile, mkdir, mkdtemp, realpath, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test, type TestContext } from 'node:test'
import { checkoutRoot } from '../server/checkoutRoot.ts'
import { COMMIT_REVALIDATION_MS } from '../server/infra/fileStamp.ts'
import { python, pythonCli } from '../server/infra/pythonCli.ts'
import { stopDatasetWorkers } from '../server/storage/datasets.ts'

const run = pythonCli('Catalog fixture', { maxBuffer: 1024 * 1024, timeout: 60_000 })

const store = (root: string, ...paths: string[]) => run(['-c', `
import sys
from pathlib import Path
from backend.storage import for_root
from backend.storage.path_io import atomic_write_bytes
for name in ("fundamentals", "positioning", "trade"):
    for_root(sys.argv[1]).database(name).migrate()
for path in sys.argv[2:]:
    atomic_write_bytes(Path(sys.argv[1], path), b"observation_date,value\\n2026-01-02,1\\n")
`, root, ...paths], checkoutRoot)

/** Hold a write transaction in another process, as a collector does, until release(). */
async function writer(t: TestContext, root: string, database: string) {
  const child = spawn(python(checkoutRoot), ['-c', `
import sys
from backend.storage import for_root
with for_root(sys.argv[1]).write(sys.argv[2]) as con:
    print("held", flush=True)
    sys.stdin.read()
    sys.exit()
`, root, database], { cwd: checkoutRoot, stdio: ['pipe', 'pipe', 'inherit'] })
  const closed = new Promise(resolve => child.once('close', resolve))
  const release = () => {
    child.stdin.end()
    return closed
  }
  t.after(release)
  await new Promise((resolve, reject) => {
    child.stdout.once('data', resolve)
    child.once('close', () => reject(new Error('Fixture writer exited')))
  })
  return release
}

test('navigation reads only its own databases and never presents a failed read as an empty catalog', async t => {
  const root = await realpath(await mkdtemp(join(tmpdir(), 'catalog-read-')))
  t.after(async () => {
    stopDatasetWorkers()
    delete process.env.SR_RUNTIME_ROOT
    delete process.env.SR_WEB_STORAGE_LOCK_TIMEOUT
    await rm(root, { recursive: true, force: true })
  })
  Object.assign(process.env, { SR_RUNTIME_ROOT: root, SR_WEB_STORAGE_LOCK_TIMEOUT: '0.5' })
  await mkdir(join(root, 'config'))
  await copyFile(join(checkoutRoot, 'config/fred_series.json'), join(root, 'config/fred_series.json'))
  const { loadCatalog, loadEia, loadFred } = await import('../server/catalog/catalogData.ts')
  let now = COMMIT_REVALIDATION_MS * 10_000
  t.mock.method(Date, 'now', () => now)

  await store(root, 'data/clean/eia/a.csv', 'data/clean/cftc/wti_ice.csv', 'data/model/oil_monthly_features.csv',
    'data/clean/comtrade/x.csv')

  const releaseFundamentals = await writer(t, root, 'fundamentals')
  await assert.rejects(loadCatalog(), { status: 503 })
  await releaseFundamentals()

  // Collectors of unrelated databases write all day.
  const releaseTrade = await writer(t, root, 'trade')
  const { groups } = await loadCatalog()
  await releaseTrade()
  assert.deepEqual([groups.eia, groups.cot, groups.model], [['a.csv'], ['wti_ice.csv'], ['oil_monthly_features.csv']])

  // The revalidation window ends while a collector writes: the list of the same commit still answers.
  now += COMMIT_REVALIDATION_MS
  const releaseAgain = await writer(t, root, 'fundamentals')
  assert.deepEqual((await loadCatalog()).groups, groups)
  await releaseAgain()

  // A published commit is visible to the next request.
  await store(root, 'data/clean/eia/b.csv')
  assert.deepEqual((await loadCatalog()).groups.eia, ['a.csv', 'b.csv'])

  // A revised EIA value is dated from its revision, not from the first collection of its period.
  await copyFile(join(checkoutRoot, 'config/eia_series.json'), join(root, 'config/eia_series.json'))
  await run(['-c', `
import sys
from pathlib import Path
from backend.storage.path_io import atomic_write_bytes
atomic_write_bytes(Path(sys.argv[1], "data/clean/eia/a.csv"), b"""period,value,first_seen_at,revision_first_seen_at
2026-10-02,1,2026-10-07T15:00:00+00:00,2026-10-14T15:00:00+00:00
""")
atomic_write_bytes(Path(sys.argv[1], "data/clean/eia/legacy.csv"), b"""period,value,first_seen_at
2026-10-02,1,2026-10-07T15:00:00+00:00
""")
atomic_write_bytes(Path(sys.argv[1], "data/clean/eia/pricing_wti_spot.csv"), b"""period,series,value,first_seen_at
2026-10-02,RWTC,70,2026-10-07T15:00:00+00:00
""")
`, root], checkoutRoot)
  assert.equal((await loadEia('a')).meta.availableDate, '2026-10-14T15:00:00+00:00')
  assert.equal((await loadEia('legacy')).meta.availableDate, null)
  const spot = await loadFred('wti_daily')
  assert.equal(spot.meta.availableDate, null)
  assert.equal(spot.points[0]?.value, 70)
})
