import assert from 'node:assert/strict'
import { mkdir, mkdtemp, readFile, rm, utimes, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { loadPublishedDashboard } from '../server/research/dashboardPublication.ts'
import { HttpRequestError } from '../server/infra/httpRequest.ts'
import { loadInventoryIntel } from '../server/research/inventoryIntel.ts'
import { loadMarketStructure } from '../server/research/marketStructure.ts'
import { loadSupplyDemand } from '../server/research/supplyDemand.ts'

test('identical misses share work while different dashboards and views run independently', async t => {
  const root = await mkdtemp(join(tmpdir(), 'dashboard-miss-'))
  t.after(() => rm(root, { force: true, recursive: true }))
  const calls: string[][] = []
  const blocked = Promise.withResolvers<string>()
  const started = Promise.withResolvers<void>()
  const run = async (args: string[]) => {
    const [, , name, view] = args
    calls.push(args.slice(2))
    if (name === 'inventory-intel' && view === 'overview') {
      started.resolve()
      return blocked.promise
    }
    return JSON.stringify({ ok: true, data: { name, view } })
  }
  const first = loadPublishedDashboard(root, 'inventory-intel', 'overview', HttpRequestError, 5, run)
  await started.promise
  const identical = loadPublishedDashboard(root, 'inventory-intel', 'overview', HttpRequestError, 5, run)
  try {
    assert.deepEqual(await loadPublishedDashboard(root, 'supply-demand', 'signals', HttpRequestError, undefined, run),
      { name: 'supply-demand', view: 'signals' })
    assert.deepEqual(await loadPublishedDashboard(root, 'inventory-intel', 'signals', HttpRequestError, 5, run),
      { name: 'inventory-intel', view: 'signals' })
  } finally {
    blocked.resolve(JSON.stringify({ ok: true, data: { value: 42 } }))
  }
  assert.deepEqual(await Promise.all([first, identical]), [{ value: 42 }, { value: 42 }])
  assert.deepEqual(calls, [
    ['inventory-intel', 'overview', '5'], ['supply-demand', 'signals'], ['inventory-intel', 'signals', '5'],
  ])
})

test('a fresh published view bypasses Python and a failed fallback can be retried', async t => {
  const root = await mkdtemp(join(tmpdir(), 'dashboard-hit-'))
  t.after(() => rm(root, { force: true, recursive: true }))
  const directory = join(root, 'state', 'fundamentals')
  const path = join(directory, 'inventory-intel-v3.json')
  await mkdir(directory, { recursive: true })
  await writeFile(path, JSON.stringify({ deadline: Date.now() / 1000 + 300, signals: { value: 7 }, window: 5 }))
  let attempts = 0
  const run = async () => ++attempts === 1
    ? JSON.stringify({ ok: false, error: 'catalog busy', status: 503 })
    : JSON.stringify({ ok: true, data: { value: 8 } })
  const load = () => loadPublishedDashboard(root, 'inventory-intel', 'signals', HttpRequestError, 5, run)
  assert.deepEqual(await load(), { value: 7 })
  assert.equal(attempts, 0)
  const old = new Date(Date.now() - 181_000)
  await utimes(path, old, old)
  await assert.rejects(load(), { status: 503 })
  assert.deepEqual(await load(), { value: 8 })
})

test('dashboard routes pass the requested view to Python and prefer published responses', async t => {
  const root = await mkdtemp(join(tmpdir(), 'dashboard-routes-'))
  t.after(() => rm(root, { force: true, recursive: true }))
  const state = join(root, 'state', 'fundamentals')
  const bin = join(root, '.venv', 'bin')
  await mkdir(state, { recursive: true })
  await mkdir(bin, { recursive: true })
  await mkdir(join(root, 'config'))
  await writeFile(join(root, 'config', 'inventory_intel.json'), '{"seasonal":{"default_window":5}}')
  const previous = process.env.PYTHON
  process.env.PYTHON = join(bin, 'python')
  t.after(() => {
    if (previous === undefined) delete process.env.PYTHON
    else process.env.PYTHON = previous
  })
  await writeFile(join(bin, 'python'), `#!/bin/sh
printf '%s/%s\n' "$3" "$4" >> calls
printf '{"ok":true,"data":{"name":"%s","view":"%s"}}' "$3" "$4"
`, { mode: 0o700 })
  const deadline = Date.now() / 1000 + 300
  const bundle = (name: string) => ({
    overview: { name, view: 'overview' }, signals: { name, view: 'signals' }, deadline, window: 5,
  })
  await writeFile(join(state, 'supply-demand-v4.json'), JSON.stringify(bundle('old')))
  await writeFile(join(state, 'market-structure-v3.json'), JSON.stringify(bundle('old')))
  const readAll = () => Promise.all([
    loadInventoryIntel(root, 'overview', new URLSearchParams('window=5')),
    loadSupplyDemand(root, 'signals', new URLSearchParams()),
    loadMarketStructure(root, 'overview', new URLSearchParams()),
    loadInventoryIntel(root, 'signals', new URLSearchParams()),
  ])
  const views = [
    bundle('inventory-intel').overview, bundle('supply-demand').signals,
    bundle('market-structure').overview, bundle('inventory-intel').signals,
  ]
  assert.deepEqual(await readAll(), views)
  const calls = await readFile(join(root, 'calls'), 'utf8')
  assert.deepEqual(calls.trim().split('\n').sort(), views.map(({ name, view }) => `${name}/${view}`).sort())
  for (const name of new Set(views.map(view => view.name))) {
    await writeFile(join(state, `${name}-v${{ 'inventory-intel': 3, 'supply-demand': 5, 'market-structure': 4 }[name]}.json`), JSON.stringify(bundle(name)))
  }
  assert.deepEqual(await readAll(), views)
  assert.equal(await readFile(join(root, 'calls'), 'utf8'), calls)
})
