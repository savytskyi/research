import assert from 'node:assert/strict'
import childProcess, { ChildProcess } from 'node:child_process'
import { EventEmitter, once } from 'node:events'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { syncBuiltinESMExports } from 'node:module'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test, type TestContext } from 'node:test'
import { startScheduler } from '../server/operations/dataSources.ts'

const RETRY_MS = 15_000

async function fixture(t: TestContext) {
  const root = await mkdtemp(join(tmpdir(), 'web-scheduler-'))
  const missingExecutable = join(root, 'missing-python')
  const originalSpawn = childProcess.spawn
  const children: ChildProcess[] = []
  let executableAvailable = false
  const terminated: string[] = []
  const spawn = t.mock.method(childProcess, 'spawn', (_command: string, args: string[], options: childProcess.SpawnOptions) => {
    assert.deepEqual(args, ['-m', 'scripts.sync_scheduler'])
    assert.equal(options.cwd, root)
    if (!executableAvailable) return originalSpawn(missingExecutable, [], options)
    const child = new ChildProcess()
    child.pid = 1234
    child.kill = (signal) => {
      terminated.push(String(signal))
      return true
    }
    children.push(child)
    queueMicrotask(() => child.emit('spawn'))
    return child
  })
  syncBuiltinESMExports()
  t.mock.timers.enable({ apis: ['setTimeout'] })

  const logs: string[] = []
  const events = new EventEmitter()
  let stop: (() => void) | undefined
  t.after(async () => {
    stop?.()
    spawn.mock.restore()
    syncBuiltinESMExports()
    await rm(root, { recursive: true, force: true })
  })
  return {
    root, children, spawn, logs, terminated,
    recover() { executableAvailable = true },
    nextLog: async () => (await once(events, 'log'))[0] as string,
    start(setting: string | null = '1') {
      const previous = { SR_TEST_MODE: process.env.SR_TEST_MODE, SR_SCHEDULER: process.env.SR_SCHEDULER }
      delete process.env.SR_TEST_MODE
      if (setting === null) delete process.env.SR_SCHEDULER
      else process.env.SR_SCHEDULER = setting
      try {
        stop = startScheduler(root, (message) => {
          logs.push(message)
          events.emit('log', message)
        })
      } finally {
        for (const key of ['SR_TEST_MODE', 'SR_SCHEDULER'] as const) {
          const value = previous[key]
          if (value === undefined) delete process.env[key]
          else process.env[key] = value
        }
      }
    },
    stop() { stop?.() },
  }
}

test('missing executable retries repeatedly, recovers, and shares the exit restart path', async (t) => {
  const scheduler = await fixture(t)
  scheduler.start()
  assert.match(await scheduler.nextLog(), /could not start: .*ENOENT; retrying/)
  t.mock.timers.tick(RETRY_MS)
  assert.match(await scheduler.nextLog(), /could not start: .*ENOENT; retrying/)
  assert.equal(scheduler.spawn.mock.callCount(), 2)

  scheduler.recover()
  t.mock.timers.tick(RETRY_MS)
  assert.match(await scheduler.nextLog(), /started \(pid 1234\)/)

  const [child] = scheduler.children
  child.emit('exit', 75, null)
  child.emit('error', new Error('late error'))
  assert.match(scheduler.logs.at(-1) ?? '', /another scheduler is running/)
  t.mock.timers.tick(RETRY_MS * 4 - 1)
  assert.equal(scheduler.spawn.mock.callCount(), 3)
  t.mock.timers.tick(1)
  assert.match(await scheduler.nextLog(), /started \(pid 1234\)/)
  assert.equal(scheduler.spawn.mock.callCount(), 4)

  scheduler.stop()
  scheduler.children[1].emit('exit', null, 'SIGTERM')
  t.mock.timers.tick(RETRY_MS * 4)
  assert.deepEqual(scheduler.terminated, ['SIGTERM'])
  assert.equal(scheduler.spawn.mock.callCount(), 4)
})

test('log-open failure retries and recovers after the log path is repaired', async (t) => {
  const scheduler = await fixture(t)
  const logPath = join(scheduler.root, 'logs', 'scheduler', 'scheduler.log')
  await mkdir(logPath, { recursive: true })
  scheduler.recover()
  scheduler.start()
  assert.match(await scheduler.nextLog(), /could not start: EISDIR: .*; retrying/)
  assert.equal(scheduler.spawn.mock.callCount(), 0)
  await rm(logPath, { recursive: true })
  t.mock.timers.tick(RETRY_MS)
  assert.match(await scheduler.nextLog(), /started \(pid 1234\)/)
  scheduler.children[0].emit('exit', null, 'SIGKILL')
  assert.match(scheduler.logs.at(-1) ?? '', /exited with SIGKILL; restarting/)
  t.mock.timers.tick(RETRY_MS)
  assert.match(await scheduler.nextLog(), /started \(pid 1234\)/)
})

test('shutdown cancels a pending startup retry', async (t) => {
  const scheduler = await fixture(t)
  scheduler.start()
  assert.match(await scheduler.nextLog(), /ENOENT; retrying/)
  scheduler.stop()
  t.mock.timers.tick(RETRY_MS * 4)
  assert.equal(scheduler.spawn.mock.callCount(), 1)
})

test('scheduler requires an opt-in and accepts a quoted dotenv flag with a comment', async t => {
  const scheduler = await fixture(t)
  scheduler.recover()

  scheduler.start(null)
  assert.match(scheduler.logs.at(-1) ?? '', /disabled by SR_SCHEDULER/)
  await writeFile(join(scheduler.root, '.env'), 'SR_SCHEDULER="1" # enable\n')
  scheduler.start('')
  assert.match(scheduler.logs.at(-1) ?? '', /disabled by SR_SCHEDULER/)
  assert.equal(scheduler.spawn.mock.callCount(), 0)

  scheduler.start(null)
  assert.match(await scheduler.nextLog(), /started \(pid 1234\)/)
  assert.equal(scheduler.spawn.mock.callCount(), 1)
})
