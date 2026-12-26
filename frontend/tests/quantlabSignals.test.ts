import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { cpSync, mkdirSync, mkdtempSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { resolve } from 'node:path'
import test from 'node:test'
import { gzipSync } from 'node:zlib'
import { readManifest } from '../server/plugins/manifest.ts'
import { PluginRuntime } from '../server/plugins/runtime.ts'
import { savedResearch } from '../server/research/savedResearch.ts'
import { progressLine, signalResearch } from '../server/research/signals.ts'
import { backtestRuns, savedStrategies } from '../server/research/strategies.ts'
import { until } from './until.ts'

const root = resolve(import.meta.dirname, '../..')
const example = resolve(root, 'docs/examples/quantlab-extension')
// The core repository tracks no plugin manifest (scripts/maintenance/check_distribution.py), so the copy gets one here.
const manifest = {
  id: 'org.example.levels', name: 'Example levels', description: 'A research extension.', version: '1.0.0', apiVersion: 1,
  backend: { runtime: 'python3', entry: 'service.py' }, frontend: 'frontend.mjs', research: { entry: 'signals.py' },
  pages: [], panels: [], jobs: [], dataVersion: 1, readsDataVersions: [1],
}
function copyExample(target: string) {
  cpSync(example, target, { recursive: true, filter: path => !path.includes('__pycache__') })
  writeFileSync(resolve(target, 'research-plugin.json'), JSON.stringify(manifest))
}
type Catalog = { signals: { id: string; owner: string }[]; outcomes: { id: string }[]; extensions: { id: string; status: string }[] }

test('a manifest declares one contained Python research entry', () => {
  const copy = mkdtempSync(resolve(tmpdir(), 'sr-research-'))
  try {
    copyExample(copy)
    assert.deepEqual(readManifest(copy).research, { entry: 'signals.py' })
    for (const entry of ['../signals.py', 'frontend.mjs', 'absent.py', 1]) {
      writeFileSync(resolve(copy, 'research-plugin.json'), JSON.stringify({ ...manifest, research: { entry } }))
      assert.throws(() => readManifest(copy))
    }
  } finally { rmSync(copy, { recursive: true, force: true }) }
})

test('only an installed and enabled plugin contributes its research entry', async () => {
  const folder = mkdtempSync(resolve(tmpdir(), 'sr-research-runtime-'))
  const source = resolve(folder, 'sources/example')
  mkdirSync(resolve(folder, 'checkout'))
  copyExample(source)
  const git = (...args: string[]) => execFileSync('git', ['-c', 'user.name=Fixture', '-c', 'user.email=test@example.test', ...args], { cwd: source })
  git('init', '-q')
  git('add', '.')
  git('commit', '-qm', 'v1')
  const runtime = new PluginRuntime(resolve(folder, 'runtime'), resolve(folder, 'checkout'),
    { request: async () => undefined, subscribe: () => () => {} }, resolve(folder, 'sources'))
  runtime.start()
  try {
    const id = 'org.example.levels'
    await runtime.action({ action: 'install', source, approved: true })
    assert.deepEqual(runtime.researchExtensions(), [])
    await runtime.action({ action: 'enable', id })
    const [extension] = runtime.researchExtensions()
    assert.equal(extension.id, id)
    assert.ok(extension.path.endsWith('/signals.py'))
    await runtime.action({ action: 'disable', id })
    assert.deepEqual(runtime.researchExtensions(), [])
  } finally {
    await runtime.stop()
    rmSync(folder, { recursive: true, force: true })
  }
})

test('the catalog is complete without plugins and gains an enabled plugin', async () => {
  const id = 'org.example.levels'
  const [core, extended] = await Promise.all([[], [{ id, path: resolve(example, 'signals.py') }]]
    .map(extensions => signalResearch(root, () => extensions).catalog() as Promise<Catalog>))
  assert.ok(core.signals.length > 20)
  assert.ok(core.signals.every(signal => signal.owner === 'core'))
  assert.deepEqual(extended.extensions, [{ id, status: 'loaded' }])
  assert.equal(extended.signals.length, core.signals.length + 1)
  assert.ok(extended.outcomes.some(outcome => outcome.id === `${id}.returned`))
})

test('studies run as bounded background jobs and report invalid input', async () => {
  const research = signalResearch(root, () => [], 1)
  assert.throws(() => research.start('delete', {}), { status: 404 })
  assert.throws(() => research.start('coverage', { instruments: ['--root'] }), { status: 400 })
  assert.throws(() => research.job('absent'), { status: 404 })
  const { id } = research.start('run', { instrument: 'CL' })
  const finished = (id: string) => until(() => research.job(id), ({ status }) => status !== 'queued' && status !== 'running')
  const job = await finished(id)
  assert.equal(job.status, 'failed')
  assert.match(job.error!, /Invalid from/)
  const running = research.start('run', {})
  assert.equal(research.start('run', {}).id, running.id, 'an identical request joins the active job')
  const waiting = research.start('run', { instrument: 'NG' })
  assert.throws(() => research.start('run', { instrument: 'GC' }), { status: 503 })
  assert.equal(research.cancel(waiting.id).status, 'cancelled')
  assert.equal(research.cancel(running.id).status, 'cancelled')
  const next = research.start('run', { instrument: 'SI' })
  assert.equal((await finished(next.id)).status, 'failed', 'the queue continues after a cancellation')
  assert.equal(research.job(running.id).status, 'cancelled')
})

test('progress is read from complete lines among other diagnostics', () => {
  const line = (done: number) => JSON.stringify({ progress: { done, total: 4, label: 'CL 1d' } })
  assert.deepEqual(progressLine(`warning\n${line(1)}\n${line(2)}\n`), { done: 2, total: 4, label: 'CL 1d' })
  assert.equal(progressLine(`${line(1)}\n${line(2).slice(0, 20)}`)?.done, 1)
  assert.equal(progressLine('warning'), undefined)
})

test('saved research keeps the configuration and provenance, never the result', async () => {
  const folder = mkdtempSync(resolve(tmpdir(), 'sr-saved-research-'))
  try {
    const store = savedResearch(folder)
    assert.deepEqual(await store.list(), [])
    const config = { mode: 'signal', signal: 'technical.rsi_state', instruments: ['futures:CL'] }
    const first = await store.create({ name: ' RSI ', config, provenance: { as_of: '2026-12-01T00:00:00Z', analyses: [1, 2, 3] } })
    assert.equal(first.name, 'RSI')
    assert.deepEqual(first.provenance, { as_of: '2026-12-01T00:00:00Z' })
    await store.create({ name: 'Copy', config })
    assert.equal((await store.rename(first.id, { name: 'RSI above 70' })).name, 'RSI above 70')
    assert.deepEqual((await store.list()).map(item => item.name).sort(), ['Copy', 'RSI above 70'])
    await store.remove(first.id)
    await assert.rejects(store.remove(first.id), { status: 404 })
    await assert.rejects(store.remove('../../config/settings'), { status: 404 })
    await assert.rejects(store.create({ name: '', config }), { status: 400 })
    await assert.rejects(store.create({ name: 'x', config: [] }), { status: 400 })
    assert.equal((await store.list()).length, 1)
  } finally { rmSync(folder, { recursive: true, force: true }) }
})

test('a changed strategy adds a version and keeps the earlier ones', async () => {
  const folder = mkdtempSync(resolve(tmpdir(), 'sr-strategies-'))
  try {
    const store = savedStrategies(folder)
    const strategy = { instrument: 'CL', long: { entry: { all: [] } } }
    const { id } = await store.create({ name: 'Trend', strategy })
    assert.equal((await store.update(id, { strategy })).versions.length, 1, 'an unchanged strategy adds nothing')
    const next = await store.update(id, { name: 'Trend 2', strategy: { ...strategy, timeframe: '4h' } })
    assert.deepEqual(next.versions.map(item => [item.version, item.strategy.timeframe]), [[1, undefined], [2, '4h']])
    assert.equal(next.name, 'Trend 2')
    await assert.rejects(store.create({ name: 'x', strategy: { instrument: 'CL' } }), { status: 400 })
    await store.remove(id)
    assert.deepEqual(await store.list(), [])
  } finally { rmSync(folder, { recursive: true, force: true }) }
})

test('stored backtests are listed by summary, loaded whole and deleted together', async () => {
  const folder = mkdtempSync(resolve(tmpdir(), 'sr-backtests-'))
  try {
    const runs = backtestRuns(folder)
    assert.deepEqual(await runs.list(), [])
    const target = resolve(folder, 'reports/quantlab/backtests')
    mkdirSync(target, { recursive: true })
    const id = 'a'.repeat(32)
    writeFileSync(resolve(target, `${id}.json`), JSON.stringify({ id, created_at: '2026-12-01' }))
    writeFileSync(resolve(target, `${id}.json.gz`), gzipSync(JSON.stringify({ id, trades: [1] })))
    assert.equal((await runs.list()).length, 1)
    assert.deepEqual(await runs.load(id), { id, trades: [1] })
    await runs.remove(id)
    await assert.rejects(runs.load(id), { status: 404 })
    await assert.rejects(runs.load('../secret'), { status: 404 })
  } finally { rmSync(folder, { recursive: true, force: true }) }
})
