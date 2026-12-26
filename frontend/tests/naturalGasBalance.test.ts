import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, rm } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { resolve } from 'node:path'
import { fileDatasetBackend, setDatasetBackend } from '../server/storage/datasets.ts'
import { energyDb, stopEnergyWorkers } from '../server/energy/energyDb.ts'
import { loadNaturalGasBalance } from '../server/energy/naturalGas.ts'
import { NotPublishedError } from '../server/infra/notPublished.ts'
import { retainGasBalance } from '../src/sections/commodities/gasBalanceSnapshot.ts'

test('gas balance isolates failed reads and retains only previously published sections', async t => {
  const root = await mkdtemp(resolve(tmpdir(), 'natural-gas-balance-'))
  t.after(async () => {
    stopEnergyWorkers()
    setDatasetBackend(null)
    await rm(root, { recursive: true, force: true })
  })
  let revision = 1
  let failing: string | null = null
  let unpublished = false
  const date = '2026-09-01'
  const id = 'us_working_gas_storage_east_weekly'
  setDatasetBackend({
    ...fileDatasetBackend,
    stamp: async () => String(revision),
    async read(_root, paths) {
      if (failing === 'benchmarks') throw new Error('Benchmark read failed')
      return Object.fromEntries(paths.map(path => [
        path, unpublished ? null : `observation_date,henry_hub,europe,japan_lng\n${date},${revision},,\n`,
      ]))
    },
  })
  t.mock.method(energyDb(root), 'request', async (op: string, args?: { generation?: number }) => {
    if (op === 'generation') return { generation: revision }
    assert.equal(args?.generation, revision)
    if (op === 'gas_storage') {
      if (failing === 'regionalStorage') throw new Error('Storage read failed')
      return { generation: revision, incomplete: [], series: [{ id, label: 'East working gas', points: [{ date, value: revision }] }] }
    }
    if (op === 'gas_generation') {
      if (failing === 'generation') throw new Error('Generation read failed')
      return { daily: [{ date, value: revision }], hourly: [], latest: null }
    }
    assert.equal(op, 'gas_monthly')
    if (failing === 'balance') throw new Error('Monthly balance read failed')
    if (unpublished) throw new NotPublishedError('Monthly balance not published')
    return { month: date, series: [{ id: 'gas_dry_production', points: [{ date, value: revision }] }] }
  })
  const values = {
    regionalStorage: (data: Awaited<ReturnType<typeof loadNaturalGasBalance>>) => data.regionalStorage.points.at(-1)?.[id],
    generation: (data: Awaited<ReturnType<typeof loadNaturalGasBalance>>) => data.generation.at(-1)?.value,
    balance: (data: Awaited<ReturnType<typeof loadNaturalGasBalance>>) => data.balance[0]?.points.at(-1)?.value,
    benchmarks: (data: Awaited<ReturnType<typeof loadNaturalGasBalance>>) => data.benchmarks.at(-1)?.henry_hub,
  }
  const sections = Object.keys(values) as (keyof typeof values)[]
  for (const section of sections) {
    const previous = retainGasBalance(await loadNaturalGasBalance(root), null)
    failing = section
    revision++
    const partial = await loadNaturalGasBalance(root)
    assert.ok(partial.errors[section])
    const retained = retainGasBalance(partial, previous)
    assert.deepEqual(retained.stale, [section])
    assert.deepEqual(retainGasBalance(partial, retained), retained)
    for (const key of sections) {
      assert.equal(values[key](partial), key === section ? undefined : revision, key)
      assert.equal(values[key](retained), key === section ? revision - 1 : revision, key)
    }
    failing = null
    const recovered = retainGasBalance(await loadNaturalGasBalance(root), retained)
    assert.deepEqual(recovered.stale, [])
    assert.equal(values[section](recovered), revision)
  }

  const previous = retainGasBalance(await loadNaturalGasBalance(root), null)
  unpublished = true
  revision++
  const empty = retainGasBalance(await loadNaturalGasBalance(root), previous)
  assert.deepEqual(empty.stale, [])
  assert.equal(empty.errors.balance, null)
  assert.equal(empty.errors.benchmarks, null)
  assert.deepEqual(empty.balance, [])
  assert.deepEqual(empty.benchmarks, [])
})
