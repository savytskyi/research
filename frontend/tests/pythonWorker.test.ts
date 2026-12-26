import assert from 'node:assert/strict'
import childProcess from 'node:child_process'
import { mkdir, mkdtemp, readFile, rm, stat, utimes, writeFile } from 'node:fs/promises'
import { syncBuiltinESMExports } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { fileURLToPath } from 'node:url'
import { test } from 'node:test'
import { publishedGasFundamentals } from '../server/energy/fundamentalsPublication.ts'
import { PythonWorker } from '../server/infra/pythonWorker.ts'
import { pythonCli } from '../server/infra/pythonCli.ts'
import { energyDb, fundamentalsScore, publishedFundamentals, stopEnergyWorkers } from '../server/energy/energyDb.ts'
import { until } from './until.ts'

test('read worker reuses a child, reports errors and replaces a timed-out child', async t => {
  const previous = process.env.PYTHON
  process.env.PYTHON = process.execPath
  t.after(() => {
    if (previous === undefined) delete process.env.PYTHON
    else process.env.PYTHON = previous
  })
  const options = {
    cwd: process.cwd(), timeout: 600_000,
    args: ['-e', `
      const rl = require('node:readline').createInterface({ input: process.stdin })
      rl.on('line', line => {
        const {id, op} = JSON.parse(line)
        if (op === 'hang') return
        if (op === 'busy') {
          console.log(JSON.stringify({id, ok: false, kind: 'busy', error: 'slot busy'}))
          return
        }
        const packet = op === 'fail'
          ? {id, ok: false, kind: 'test_failure', error: 'test failure'}
          : {id, ok: true, result: process.pid}
        console.log(JSON.stringify(packet))
      })
    `]
  }
  const worker = new PythonWorker(options)
  t.after(() => worker.stop())
  const pid = await worker.request<number>('read')
  await assert.rejects(worker.request('fail'), { message: 'test failure', kind: 'test_failure' })
  await assert.rejects(worker.request('busy'), { status: 503 })
  assert.deepEqual(await Promise.all([worker.request('list'), worker.request('read')]), [pid, pid])
  options.timeout = 1
  await assert.rejects(worker.request('hang'), /exceeded 1 ms/)
  options.timeout = 600_000
  assert.notEqual(await worker.request('read'), pid)
})


test('an abandoned short read keeps its child for the next request', async t => {
  const previous = process.env.PYTHON
  process.env.PYTHON = process.execPath
  t.after(() => {
    if (previous === undefined) delete process.env.PYTHON
    else process.env.PYTHON = previous
  })
  const worker = new PythonWorker({
    cwd: process.cwd(), timeout: 30_000, keepOnAbort: true,
    args: ['-e', `
      const rl = require('node:readline').createInterface({ input: process.stdin })
      rl.on('line', line => {
        const { id, args } = JSON.parse(line)
        const answer = () => console.log(JSON.stringify({ id, ok: true, result: [process.pid, args.name] }))
        if (!args.release) return answer()
        const poll = setInterval(() => {
          if (!require('node:fs').statSync(args.release).size) return
          clearInterval(poll)
          answer()
        }, 10)
      })
    `]
  })
  t.after(() => worker.stop())
  const root = await mkdtemp(join(tmpdir(), 'worker-abandon-'))
  t.after(() => rm(root, { recursive: true, force: true }))
  const release = join(root, 'release')
  await writeFile(release, '')

  const [pid] = await worker.request<[number, string]>('read', { name: 'first' })
  const controller = new AbortController()
  const abandoned = worker.request('read', { name: 'abandoned', release }, controller.signal)
  const waiting = worker.request('read', { name: 'waiting' }, controller.signal)
  const next = worker.request('read', { name: 'next' })
  controller.abort()
  await assert.rejects(abandoned, { name: 'AbortError' })
  await assert.rejects(waiting, { name: 'AbortError' })
  await writeFile(release, 'go')
  assert.deepEqual(await next, [pid, 'next'])
})

test('scores share pending work and leave the catalog on its own worker', async t => {
  const calls: Array<{ worker: PythonWorker; op: string }> = []
  const score = Promise.withResolvers<string>()
  t.mock.method(PythonWorker.prototype, 'request', function (this: PythonWorker, op: string) {
    calls.push({ worker: this, op })
    return op === 'gas_fundamentals' ? score.promise : Promise.resolve('catalog')
  })
  t.after(stopEnergyWorkers)
  const root = process.cwd()
  const first = fundamentalsScore(root, 'gas_fundamentals')
  const second = fundamentalsScore(root, 'gas_fundamentals')
  assert.equal(first, second)
  await Promise.resolve()
  assert.equal(await energyDb(root).request('generation'), 'catalog')
  assert.deepEqual(calls.map(call => call.op), ['gas_fundamentals', 'generation'])
  assert.notEqual(calls[0].worker, calls[1].worker)
  score.resolve('gas')
  assert.deepEqual(await Promise.all([first, second]), ['gas', 'gas'])
  assert.equal(await fundamentalsScore(root, 'gas_fundamentals'), 'gas')
  assert.equal(calls.length, 3)
})

test('fundamentals reads the current publication and falls back when it expires', async t => {
  const root = await mkdtemp(join(tmpdir(), 'research-fundamentals-'))
  t.after(() => rm(root, { recursive: true, force: true }))
  assert.equal(await publishedFundamentals(root, 'oil'), null)
  const state = join(root, 'state', 'fundamentals')
  await mkdir(state, { recursive: true })
  await writeFile(join(state, 'oil-v1.json'), '{"history":[{"score":12}]}')
  assert.equal(await publishedFundamentals(root, 'oil'), null)
  const file = join(state, 'oil-v3.json')
  const body = '{"history":[{"score":50}]}'
  await writeFile(file, body)
  assert.equal((await publishedFundamentals(root, 'oil'))?.toString(), body)
  const expired = new Date(Date.now() - 181_000)
  await utimes(file, expired, expired)
  assert.equal(await publishedFundamentals(root, 'oil'), null)
})

test('gas publication reuses the score after equivalent Energy generations are validated', async t => {
  const root = await mkdtemp(join(tmpdir(), 'research-gas-fundamentals-'))
  t.after(() => rm(root, { recursive: true, force: true }))
  const state = join(root, 'state', 'fundamentals')
  await mkdir(state, { recursive: true })
  const file = join(state, 'gas-v9.json')
  const body = '{"energy_generation":1}'
  await writeFile(file, body)
  let generation = 1
  const read = () => publishedGasFundamentals(root, async () => generation)
  assert.equal((await read())?.toString(), body)

  generation = 2
  assert.equal(await read(), null)
  const { ino } = await stat(file)
  const manifest = join(state, 'gas-v9.inputs.json')
  const validation = {
    inode: ino, deadline: Date.now() / 1000 + 60,
    probe: { 'energy.catalog': { generation } },
  }
  await writeFile(manifest, JSON.stringify({ ...validation, inode: ino + 1 }))
  assert.equal(await read(), null)
  await writeFile(manifest, JSON.stringify(validation))
  assert.equal((await read())?.toString(), body)
  generation = 3
  assert.equal(await read(), null)
})

const cwd = fileURLToPath(new URL('../..', import.meta.url))

const written = (file: string) => until(() => readFile(file, 'utf8').catch(() => ''))

test('a persistent worker removes queued reads and reaps a cancelled database read before serving the next one', async t => {
  const dir = await mkdtemp(join(tmpdir(), 'worker-cancel-'))
  const log = join(dir, 'started')
  const lock = join(dir, 'lock')
  const worker = new PythonWorker({
    cwd, timeout: 600_000, args: ['-c', `
import duckdb, fcntl, json, os, sys, time
from pathlib import Path
for line in sys.stdin:
    job = json.loads(line)
    if job["op"] == "queued":
        raise RuntimeError("cancelled queued read was dispatched")
    with open(sys.argv[2], "a") as lock, duckdb.connect() as db:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        value = db.execute("select 42").fetchone()[0]
        if job["op"] == "slow":
            Path(sys.argv[1]).write_text(str(os.getpid()))
            time.sleep(60)
        print(json.dumps({"id": job["id"], "ok": True, "result": value}), flush=True)
`, log, lock]
  })
  t.after(async () => {
    worker.stop()
    await rm(dir, { recursive: true, force: true })
  })
  const active = new AbortController()
  const stopped = assert.rejects(worker.request('slow', {}, active.signal), { name: 'AbortError' })
  const pid = Number(await written(log))
  const queued = new AbortController()
  const obsolete = assert.rejects(worker.request('queued', {}, queued.signal), { name: 'AbortError' })
  const needed = worker.request('needed')
  queued.abort()
  await obsolete
  assert(process.kill(pid, 0), 'cancelling a queued read leaves the running read alone')
  active.abort()
  await stopped
  assert.equal(await needed, 42, 'the replacement can acquire the same lock')
  assert.throws(() => process.kill(pid, 0), { code: 'ESRCH' })
})

test('the CLI closes unused stdin and enforces a deadline when Python ignores SIGTERM', async t => {
  const dir = await mkdtemp(join(tmpdir(), 'cli-deadline-'))
  const ready = join(dir, 'ready')
  t.after(() => rm(dir, { recursive: true, force: true }))
  t.mock.timers.enable({ apis: ['setTimeout'] })
  const unlimited = pythonCli('Fixture', { maxBuffer: 1024, timeout: 0 })
  const run = pythonCli('Fixture', { maxBuffer: 1024, timeout: 1_000 })
  assert.equal(await unlimited(['-c', 'import sys; print(len(sys.stdin.read()))'], cwd), '0\n')
  const expired = assert.rejects(run(['-c', `
import signal, sys, time
from pathlib import Path
signal.signal(signal.SIGTERM, signal.SIG_IGN)
Path(sys.argv[1]).write_text("ready")
time.sleep(600)
`, ready], cwd, undefined, new AbortController().signal), /exceeded \d+ ms/)
  await written(ready)
  t.mock.timers.tick(1_000)   // the deadline sends SIGTERM
  t.mock.timers.tick(2_000)   // SIGKILL follows
  await expired
})

test('cancelling a queued analytics CLI read prevents its subprocess from starting', async t => {
  const dir = await mkdtemp(join(tmpdir(), 'cli-queue-'))
  const marker = join(dir, 'dispatched')
  const started = t.mock.method(childProcess, 'execFile')
  syncBuiltinESMExports()
  t.after(async () => {
    started.mock.restore()
    syncBuiltinESMExports()
    await rm(dir, { recursive: true, force: true })
  })
  const owner = new AbortController()
  const run = pythonCli('Fixture', { maxBuffer: 1024, timeout: 0 })
  const busy = Array.from({ length: 8 }, () => assert.rejects(
    run(['-c', 'import time; time.sleep(60)'], cwd, undefined, owner.signal), { name: 'AbortError' },
  ))
  const waiter = new AbortController()
  const pending = assert.rejects(
    run(['-c', 'from pathlib import Path; import sys; Path(sys.argv[1]).touch()', marker], cwd, undefined, waiter.signal),
    { name: 'AbortError' },
  )
  try {
    waiter.abort()
    await pending
    assert.equal(started.mock.callCount(), 8)
  } finally {
    owner.abort()
    await Promise.all(busy)
  }
  assert.equal(await run(['-c', 'print(42)'], cwd, undefined, new AbortController().signal), '42\n')
  assert.equal(started.mock.callCount(), 9)
  await assert.rejects(readFile(marker), { code: 'ENOENT' })
})
