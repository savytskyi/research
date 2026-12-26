import assert from 'node:assert/strict'
import { mkdir, mkdtemp, realpath, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { PythonWorker, PythonWorkerError } from '../server/infra/pythonWorker.ts'
import { optionsResearchRoutes, stopOptionsResearchWorkers } from '../server/routes/optionsResearch.ts'
import { commitMarker } from '../server/storage/storagePaths.ts'

test('identical monitor requests share one read until an input or the minute changes', async t => {
  const root = await realpath(await mkdtemp(join(tmpdir(), 'options-monitor-')))
  t.after(async () => {
    stopOptionsResearchWorkers()
    await rm(root, { recursive: true, force: true })
  })
  await mkdir(join(root, 'state/storage/locks'), { recursive: true })
  let now = 60_000 * 10_000
  t.mock.method(Date, 'now', () => now)

  const first = Promise.withResolvers<unknown>()
  let answer = () => first.promise
  const calls: unknown[][] = []
  t.mock.method(PythonWorker.prototype, 'request', (...args: unknown[]) => {
    calls.push(args.slice(0, 2))
    return answer()
  })
  const route = optionsResearchRoutes(root).find(item => 'path' in item && item.path === '/api/options/research/monitor')!
  const read = async (query = 'lookback=1Y&query=', signal = new AbortController().signal) => {
    let body: unknown
    const ok = (value: unknown) => {
      body = value
    }
    const context = { url: new URL(`http://localhost/?${query}`), signal, ok }
    await route.handle!(context as unknown as Parameters<NonNullable<typeof route.handle>>[0])
    return body
  }

  const leaving = new AbortController()
  const abandoned = read(undefined, leaving.signal)
  const tabs = [read(), read(), read()]
  const other = read('lookback=3M&query=')
  // Every tab has joined the read once both distinct lookbacks have reached the worker.
  while (calls.length < 2) await new Promise(resolve => setImmediate(resolve))
  leaving.abort()
  await assert.rejects(abandoned, { name: 'AbortError' })
  first.resolve({ ok: true, data: 'first' })
  assert.deepEqual(await Promise.all([...tabs, other]), ['first', 'first', 'first', 'first'])
  assert.equal(calls.length, 2)
  assert.equal(await read(), 'first')
  assert.equal(calls.length, 2)

  const changes = [
    async () => writeFile(await commitMarker(root, 'options'), 'commit'),
    async () => writeFile(await commitMarker(root, 'equities'), 'commit'),
    () => writeFile(join(root, 'state/historical_volatility.json'), '{}'),
    async () => {
      now += 60_000
    },
  ]
  for (const [index, change] of changes.entries()) {
    await change()
    answer = async () => ({ ok: true, data: index })
    assert.equal(await read(), index)
  }

  // A failure is reported and the next request reads again.
  now += 60_000
  answer = async () => {
    throw new PythonWorkerError('exited')
  }
  await assert.rejects(read(), { status: 503 })
  answer = async () => ({ ok: false, status: 400, error: 'Select a supported lookback' })
  await assert.rejects(read(), { status: 400, message: 'Select a supported lookback' })
  answer = async () => ({ ok: true, data: 'recovered' })
  assert.equal(await read(), 'recovered')
})
