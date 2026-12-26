import assert from 'node:assert/strict'
import { mkdtemp, readFile, readdir, rm, writeFile, mkdir } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { createPulseCache, PULSE_CACHE_SCHEMA, sourceVersion } from '../server/research/pulseCache.ts'

type Pulse = { generatedAt: string; horizon: string; value: number; complete?: boolean }

function harness(dir: string, version = 'v1') {
  let clock = Date.parse('2026-11-15T12:00:00Z')
  let calls = 0
  let fail: string | null = null
  let gate: Promise<void> | null = null
  const cache = createPulseCache<Pulse>({
    dir, version, complete: pulse => pulse.complete !== false,
    now: () => new Date(clock),
    compute: async horizon => {
      calls += 1
      if (gate) await gate
      if (fail) throw new Error(fail)
      clock += 60_000
      return { generatedAt: new Date(clock).toISOString(), horizon, value: calls }
    }
  })
  return { cache, calls: () => calls, setFail: (m: string | null) => {
      fail = m
    }, setGate: (g: Promise<void> | null) => {
      gate = g
    } }
}

test('no last-known-good summary at first; a fresh one becomes it, unchanged and per horizon', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'pulse-'))
  try {
    const h = harness(dir)
    assert.equal((await h.cache.cached('swing')).pulse, null)
    const fresh = await h.cache.fresh('swing')
    const cached = await h.cache.cached('swing')
    assert.deepEqual(cached.pulse, fresh)
    assert.equal(cached.computedAt, fresh.generatedAt)  // its own computation time, never relabelled
    assert.equal((await h.cache.cached('short')).pulse, null)  // never another horizon's summary
    // Persisted atomically: one JSON file, no temporary file left.
    assert.deepEqual(await readdir(dir), ['swing.json'])
    const stored = JSON.parse(await readFile(join(dir, 'swing.json'), 'utf8'))
    assert.equal(stored.schema, PULSE_CACHE_SCHEMA)
    assert.equal(stored.computedAt, fresh.generatedAt)
  } finally { await rm(dir, { recursive: true, force: true }) }
})

test('concurrent requests share one computation; refreshing is visible while it runs', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'pulse-'))
  try {
    const h = harness(dir)
    let release!: () => void
    h.setGate(new Promise<void>(resolve => {
      release = resolve
    }))
    const a = h.cache.fresh('swing'), b = h.cache.fresh('swing'), c = h.cache.fresh('swing')
    assert.equal((await h.cache.cached('swing')).refreshing, true)
    release()
    const [ra, rb, rc] = await Promise.all([a, b, c])
    assert.equal(h.calls(), 1)
    assert.equal(ra, rb)
    assert.equal(rb, rc)
    assert.equal((await h.cache.cached('swing')).refreshing, false)
    h.setGate(null)
    await h.cache.fresh('long')
    assert.equal(h.calls(), 2)  // another horizon is its own computation
  } finally { await rm(dir, { recursive: true, force: true }) }
})

test('a failed refresh keeps the last-known-good summary and reports the error', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'pulse-'))
  try {
    const h = harness(dir)
    const good = await h.cache.fresh('swing')
    h.setFail('engine timeout')
    await assert.rejects(h.cache.fresh('swing'), /engine timeout/)
    const cached = await h.cache.cached('swing')
    assert.deepEqual(cached.pulse, good)
    assert.equal(cached.lastError?.message, 'engine timeout')
    h.setFail(null)
    await h.cache.fresh('swing')
    assert.equal((await h.cache.cached('swing')).lastError, null)
  } finally { await rm(dir, { recursive: true, force: true }) }
})

test('an incomplete summary is returned but never kept as last-known-good', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'pulse-'))
  try {
    const good = await harness(dir).cache.fresh('swing')
    const cache = createPulseCache<Pulse>({ dir, version: 'v1', complete: p => p.complete !== false,
      compute: async horizon => ({ generatedAt: '2026-11-15T13:00:00.000Z', horizon, value: 9, complete: false }) })
    assert.equal((await cache.fresh('swing')).value, 9)
    assert.deepEqual((await cache.cached('swing')).pulse, good)
  } finally { await rm(dir, { recursive: true, force: true }) }
})

test('a restarted server reads the stored summary; another version, horizon or a broken file is ignored', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'pulse-'))
  try {
    const stored = await harness(dir, 'v1').cache.fresh('swing')
    assert.deepEqual((await harness(dir, 'v1').cache.cached('swing')).pulse, stored)  // cold server
    assert.equal((await harness(dir, 'v2').cache.cached('swing')).pulse, null)  // other summary rules
    const entry = JSON.parse(await readFile(join(dir, 'swing.json'), 'utf8'))
    await writeFile(join(dir, 'short.json'), JSON.stringify({ ...entry, horizon: 'short' }))  // pulse is still swing
    assert.equal((await harness(dir, 'v1').cache.cached('short')).pulse, null)
    await writeFile(join(dir, 'long.json'), '{"schema":1,')
    assert.equal((await harness(dir, 'v1').cache.cached('long')).pulse, null)
    await writeFile(join(dir, 'swing.json'), JSON.stringify({ ...entry, computedAt: '2026-01-01T00:00:00.000Z' }))
    assert.equal((await harness(dir, 'v1').cache.cached('swing')).pulse, null)  // relabelled time: rejected
  } finally { await rm(dir, { recursive: true, force: true }) }
})

test('sourceVersion changes when the entry file or anything it imports changes', async () => {
  const dir = await mkdtemp(join(tmpdir(), 'pulse-src-'))
  try {
    await mkdir(join(dir, 'lib'))
    await writeFile(join(dir, 'entry.ts'), "import { a } from './lib/a.ts'\nexport const x = a\n")
    await writeFile(join(dir, 'lib/a.ts'), "import { b } from './b'\nexport const a = b\n")
    await writeFile(join(dir, 'lib/b.ts'), 'export const b = 1\n')
    const v1 = sourceVersion(join(dir, 'entry.ts'), dir)
    assert.equal(sourceVersion(join(dir, 'entry.ts'), dir), v1)
    await writeFile(join(dir, 'lib/b.ts'), 'export const b = 2\n')  // transitive import
    assert.notEqual(sourceVersion(join(dir, 'entry.ts'), dir), v1)
  } finally { await rm(dir, { recursive: true, force: true }) }
})

test('a background refresh survives a disconnected subscriber and publishes once', async t => {
  const dir = await mkdtemp(join(tmpdir(), 'pulse-background-'))
  t.after(() => rm(dir, { recursive: true, force: true }))
  const ready = Promise.withResolvers<void>()
  const started = Promise.withResolvers<AbortSignal>()
  const cache = createPulseCache({
    dir, version: 'test', complete: () => true,
    async compute(horizon, signal) {
      started.resolve(signal)
      await ready.promise
      return { generatedAt: '2026-01-03T00:00:00.000Z', horizon }
    },
  })
  const caller = new AbortController()
  const abandoned = assert.rejects(cache.fresh('swing', caller.signal), { name: 'AbortError' })
  const signal = await started.promise
  const background = cache.fresh('swing')
  caller.abort()
  await abandoned
  assert.equal(signal.aborted, false)
  ready.resolve()
  const pulse = await background
  assert.deepEqual((await cache.cached('swing')).pulse, pulse)
})
