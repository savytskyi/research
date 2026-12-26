import assert from 'node:assert/strict'
import { mkdtemp, readFile, realpath, rm } from 'node:fs/promises'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { createServer as createViteServer } from 'vite'
import { checkoutRoot } from '../server/checkoutRoot.ts'
import { COMMIT_REVALIDATION_MS } from '../server/infra/fileStamp.ts'
import { startPython } from '../server/infra/pythonCli.ts'
import type { loadNormalizedCot } from '../server/catalog/catalogData.ts'

const fixture = `
import os
from pathlib import Path
import signal
import sys
from unittest.mock import patch

from backend.storage import backup, for_root
from backend.storage.path_io import atomic_write_bytes

root, action, value = Path(sys.argv[1]), sys.argv[2], sys.argv[3]
storage = for_root(root)
db = storage.database("positioning")

def fail_marker(mark):
    if action == "interrupt":
        os.kill(os.getpid(), signal.SIGKILL)
    raise PermissionError("fixture marker failure")

if action == "restore":
    saved = next((root / "backups").iterdir())
    restored = root / "restored"
    assert backup.restore(storage, saved, restored)["ok"]
    # Simulate the fixture's restore cutover. Retire the old WAL together
    # with its database so the restored file only sees its own contents.
    with db.lock.exclusive(storage.settings.lock_timeout, "normal"):
        wal = db.path.with_suffix(".duckdb.wal")
        if wal.exists():
            wal.rename(root / "retired.wal")
        os.replace(restored / db.path.name, db.path)
elif action == "backup":
    backup.create(storage, root / "backups", databases=["positioning"])
elif action == "derived":
    with db.write(mark="derived") as con:
        con.execute("CREATE TABLE fixture_cache AS SELECT 1 AS value")
else:
    def write():
        with db.write():
            for name, report in [("cl_nymex", ""), ("cl_nymex_fo", "combined")]:
                path = root / "data/clean/cftc" / (name + ".csv")
                atomic_write_bytes(path, (
                    "observation_date,open_interest,managed_money_net,report\\n"
                    f"2026-11-03,1400,{value},{report}\\n"
                ).encode())
            if action == "fail":
                atomic_write_bytes(root / "data/clean/cftc/fixture.csv", b"observation_date,value\\n2026-11-03,1\\n")

    if action in ("fail", "interrupt"):
        with patch.object(db, "_touch", side_effect=fail_marker):
            write()
    else:
        write()
`

test('DuckDB marker loss revalidates the live COT endpoint and dataset caches after a bounded interval', async t => {
  const root = await realpath(await mkdtemp(join(tmpdir(), 'commit-revalidation-')))
  process.env.SR_RUNTIME_ROOT = root
  t.after(async () => {
    delete process.env.SR_RUNTIME_ROOT
    await rm(root, { force: true, recursive: true })
  })
  const vite = await createViteServer({
    configFile: false, server: { middlewareMode: true }, optimizeDeps: { noDiscovery: true }, logLevel: 'silent',
  })
  const { createLocalApi } = await vite.ssrLoadModule('/server/localApi.ts') as typeof import('../server/localApi.ts')
  const { datasetStamp, listDatasets, selectDataset, stopDatasetWorkers } = await vite.ssrLoadModule('/server/storage/datasets.ts') as typeof import('../server/storage/datasets.ts')
  const api = createLocalApi(join(root, 'frontend'), '/', 'preview')
  const server = createServer((req, res) => void api.handle(req, res, () => res.end()))
  t.after(async () => {
    server.closeAllConnections()
    await new Promise<void>(resolve => server.close(() => resolve()))
    stopDatasetWorkers()
    await vite.close()
  })
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
  const address = server.address()
  assert(address && typeof address !== 'string')
  const read = async (id = 'wti') => {
    const response = await fetch(`http://127.0.0.1:${address.port}/api/cot/${id}`)
    assert.equal(response.status, 200, response.statusText)
    const result = await response.json() as Awaited<ReturnType<typeof loadNormalizedCot>>
    return result.points[0]?.managedNet
  }
  const run = (action: string, value = 0) => startPython(checkoutRoot, ['-c', fixture, root, action, String(value)],
    { maxBuffer: 1024 * 1024 }).result
  const write = async (action: string, value = 0) => {
    const result = await run(action, value)
    assert.equal(result.failure, null, result.stderr)
    return result.stderr
  }

  let now = COMMIT_REVALIDATION_MS * 10_000
  t.mock.method(Date, 'now', () => now)
  const marker = join(root, 'state/storage/locks/positioning.data.commit')
  const commit = () => readFile(marker, 'utf8')
  const path = 'data/clean/cftc/cl_nymex.csv'
  const select = { path, columns: ['managed_money_net'] }
  const list = () => listDatasets(root, 'data/clean/cftc/', ['positioning'])

  await write('normal', 100)
  await write('backup')
  const firstMarker = await commit()
  assert.equal(await read(), 100)
  assert.equal(await selectDataset(root, select), 'managed_money_net\n100\n')
  const initialPaths = [path, 'data/clean/cftc/cl_nymex_fo.csv']
  assert.deepEqual(await list(), initialPaths)

  assert.match(await write('fail', 200), /database write committed but data cache marker publication failed/)
  assert.equal(await commit(), firstMarker)
  now += COMMIT_REVALIDATION_MS - 1
  assert.equal(await read(), 100)
  assert.equal(await selectDataset(root, select), 'managed_money_net\n100\n')
  assert.deepEqual(await list(), initialPaths)
  assert.equal(await read('wti_fo'), 200)
  now++
  assert.equal(await read(), 200)
  assert.equal(await selectDataset(root, select), 'managed_money_net\n200\n')
  assert.deepEqual(await list(), [...initialPaths, 'data/clean/cftc/fixture.csv'])

  const interrupted = await run('interrupt', 300)
  assert.equal(interrupted.failure?.signal, 'SIGKILL', interrupted.stderr)
  assert.equal(await commit(), firstMarker)
  assert.equal(await read(), 200)
  now += COMMIT_REVALIDATION_MS
  assert.equal(await read(), 300)

  await write('normal', 400)
  const latestMarker = await commit()
  assert.notEqual(latestMarker, firstMarker)
  assert.equal(await read(), 400)

  const beforeDerived = await datasetStamp(root, path)
  await write('derived')
  assert.equal(await commit(), latestMarker)
  assert.ok(await readFile(join(root, 'state/storage/locks/positioning.derived.commit'), 'utf8'))
  assert.equal(await datasetStamp(root, path), beforeDerived)
  assert.equal(await read(), 400)

  await write('restore')
  assert.equal(await commit(), latestMarker)
  assert.notEqual(await datasetStamp(root, path), beforeDerived)
  assert.equal(await read(), 100)
  assert.deepEqual(await list(), initialPaths)
})
