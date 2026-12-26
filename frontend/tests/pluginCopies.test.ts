import assert from 'node:assert/strict'
import { execFileSync, spawn } from 'node:child_process'
import { createHash, randomUUID } from 'node:crypto'
import { once } from 'node:events'
import { appendFileSync, existsSync, mkdirSync, mkdtempSync, readFileSync, readdirSync, realpathSync, renameSync, rmSync, symlinkSync, utimesSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { resolve } from 'node:path'
import test, { type TestContext } from 'node:test'
import { inspectWith, tidyCopies, type CopyOptions, type Inspect } from '../server/plugins/copies.ts'
import { PluginRuntime } from '../server/plugins/runtime.ts'

const id = 'org.test.copies'
const checkout = resolve(import.meta.dirname, '../..')
const manifestName = '.recovery-copy.json'

/** The Python inspector without its database checks. */
const inspect: Inspect = async path => ({
  files: Object.fromEntries(readdirSync(path).filter(name => name !== manifestName).map(name => {
    const bytes = readFileSync(resolve(path, name))
    return [name, [bytes.length, createHash('sha256').update(bytes).digest('hex')]]
  })),
  problems: [],
})

function fixture(t: TestContext, count: number) {
  const root = realpathSync(mkdtempSync(resolve(tmpdir(), 'sr-plugin-copies-')))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  const directory = resolve(root, 'data', id)
  mkdirSync(directory, { recursive: true })
  const add = (name: string = randomUUID()) => {
    mkdirSync(resolve(directory, name))
    writeFileSync(resolve(directory, name, 'history'), name)
    return name
  }
  const retired = Array.from({ length: count }, () => add())
  const active = add()
  const tidy = (options?: Partial<CopyOptions>) => tidyCopies({ root, id, active, retired, keep: 3, inspect, ...options })
  return { root, directory, add, retired, active, tidy, left: () => readdirSync(directory).sort() }
}

test('surplus verified copies are removed oldest first by registry order, whatever their times say', async t => {
  const { directory, retired, active, tidy, left } = fixture(t, 5)
  retired.forEach((name, index) => {
    const odd = new Date(index % 2 ? 0 : '2090-01-01')
    utimesSync(resolve(directory, name), odd, odd)
  })
  retired.reverse()
  const planned = await tidy({ dryRun: true })
  assert.equal(left().length, 6)
  assert.equal(existsSync(resolve(directory, retired[0], manifestName)), false)
  const report = await tidy()
  assert.deepEqual(report, planned)
  assert.deepEqual(report.removed, retired.slice(0, 2))
  assert.deepEqual(left(), [...retired.slice(2), active].sort())
  assert.equal(report.copies, 3)
  assert(report.freedBytes > 0 && report.bytes > 0)
  assert.deepEqual((await tidy({ keep: 1 })).removed.length, 2)
  assert.deepEqual(left(), [retired[4], active].sort())
})

test('copies from before manifests stay until they are verified explicitly, and count as older', async t => {
  const { add, retired, active, tidy, left } = fixture(t, 0)
  const old = [add(), add('restored-20261220120000')]
  retired.push(add())
  const kept = await tidy({ keep: 1 })
  assert.deepEqual([kept.removed, kept.copies, kept.recorded], [[], 3, 1])
  assert.equal(left().length, 4)
  const report = await tidy({ keep: 1, verifyOld: true })
  assert.deepEqual(report.removed.toSorted(), old.sort())
  assert.deepEqual(left(), [retired[0], active].sort())
})

test('a damaged or unverified newest copy stops every removal', async t => {
  const { directory, retired, tidy, left } = fixture(t, 5)
  await tidy({ keep: 9 })
  appendFileSync(resolve(directory, retired[4], 'history'), 'damage')
  const damaged = await tidy({ keep: 1 })
  assert.deepEqual(damaged.removed, [])
  assert.match(damaged.notes.join(), /newest recovery copy is not verified/)
  rmSync(resolve(directory, retired[4], manifestName))
  const failing: Inspect = async path => ({ ...await inspect(path), problems: path.endsWith(retired[4]) ? ['history: OSError'] : [] })
  assert.deepEqual((await tidy({ keep: 1, inspect: failing })).removed, [])
  assert.equal(left().length, 6)
})

test('a damaged older copy is neither counted nor removed', async t => {
  const { directory, retired, active, tidy, left } = fixture(t, 5)
  await tidy({ keep: 9 })
  writeFileSync(resolve(directory, retired[3], 'extra'), '')
  writeFileSync(resolve(directory, retired[0], 'history'), '')
  const report = await tidy({ keep: 2 })
  assert.deepEqual(report.removed, [retired[1]])
  assert.deepEqual(left(), [retired[0], retired[2], retired[3], retired[4], active].sort())
})

test('links, unknown names and a missing active directory are left alone', async t => {
  const { root, directory, add, active, tidy, left } = fixture(t, 4)
  const outside = resolve(root, 'outside')
  mkdirSync(outside)
  writeFileSync(resolve(outside, 'history'), 'precious')
  writeFileSync(resolve(outside, manifestName), JSON.stringify({ version: 1, files: (await inspect(outside)).files }))
  const link = randomUUID()
  symlinkSync(outside, resolve(directory, link))
  symlinkSync(outside, resolve(directory, `.trash-${randomUUID()}`))
  const unknown = ['notes', `${randomUUID()}.partial`, '.trash-notes'].map(add)
  writeFileSync(resolve(directory, randomUUID()), 'a file with a copy name')
  const report = await tidy({ keep: 1, verifyOld: true })
  assert.equal(report.removed.length, 3)
  assert.equal(report.unrecognised.length, 6)
  for (const name of [link, ...unknown]) assert(left().includes(name))
  assert.equal(readFileSync(resolve(outside, 'history'), 'utf8'), 'precious')

  add()
  renameSync(resolve(directory, active), resolve(root, 'moved'))
  const missing = await tidy({ keep: 1, verifyOld: true })
  assert.deepEqual(missing.removed, [])
  assert.match(missing.notes.join(), /active data directory is missing/)
  assert.deepEqual((await tidy({ keep: 1, active: undefined })).removed, [])

  renameSync(directory, resolve(root, 'elsewhere'))
  symlinkSync(resolve(root, 'elsewhere'), directory)
  await assert.rejects(tidy({ keep: 1 }), /not a plain directory/)
})

test('a killed removal leaves no directory that looks like a copy, and the next run finishes it', async t => {
  const { root, directory, retired, active, tidy, left } = fixture(t, 2)
  for (let count = 0; count < 3000; count++) writeFileSync(resolve(directory, retired[0], `part-${count}`), '')
  await tidy()
  const module = resolve(checkout, 'frontend/server/plugins/copies.ts')
  const child = spawn(process.execPath, ['--experimental-strip-types', '--input-type=module', '-e', `
    import { readFileSync } from 'node:fs'
    import { tidyCopies } from ${JSON.stringify(module)}
    const inspect = async path => ({ files: JSON.parse(readFileSync(path + '/${manifestName}')).files, problems: [] })
    await tidyCopies({ ...${JSON.stringify({ root, id, active, retired, keep: 1 })}, inspect })
  `], { stdio: 'ignore' })
  const trash = `.trash-${retired[0]}`
  while (!existsSync(resolve(directory, trash)) && existsSync(resolve(directory, retired[0]))) assert.equal(child.exitCode, null)
  child.kill('SIGKILL')
  await once(child, 'close')
  assert.equal(existsSync(resolve(directory, retired[0])), false)
  // The state right after the rename, in case the child had already finished.
  mkdirSync(resolve(directory, trash), { recursive: true })
  assert.match((await tidy({ dryRun: true })).notes.join(), /interrupted removal/)
  assert.equal((await tidy()).copies, 1)
  assert.deepEqual(left(), [retired[1], active].sort())
})

const worker = `
import { createInterface } from 'node:readline'
import { appendFileSync, existsSync, readFileSync } from 'node:fs'
import { DatabaseSync } from 'node:sqlite'
import { join } from 'node:path'
let database
for await (const line of createInterface({ input: process.stdin })) {
  const { id, method, params } = JSON.parse(line)
  let result = {}
  if (method === 'hello') {
    database = new DatabaseSync(join(params.dataDirectory, 'history.sqlite'))
    database.exec('CREATE TABLE IF NOT EXISTS starts(x); INSERT INTO starts VALUES (1)')
    result = { apiVersion: 1 }
  }
  if (method === 'health') result = { healthy: true }
  if (method === 'request') result = { status: 200, data: database.prepare('SELECT count(*) AS n FROM starts').get().n }
  console.log(JSON.stringify({ id, ok: true, result }))
}
`

test('upgrades keep the configured copies under the storage lock and rollback works after cleanup end to end', { timeout: 60_000 }, async t => {
  const root = realpathSync(mkdtempSync(resolve(tmpdir(), 'sr-plugin-retention-')))
  const previousKeep = process.env.SR_PLUGIN_RECOVERY_COPIES
  process.env.SR_PLUGIN_RECOVERY_COPIES = '2'
  const manifest = { id, name: 'Copies', description: 'Fixture', version: '1.0.0', apiVersion: 1, backend: { runtime: 'node', entry: 'worker.mjs' },
    frontend: 'ui.mjs', pages: [], panels: [], settings: [], jobs: [], capabilities: [], dataVersion: 1, readsDataVersions: [1] }
  const release = (revision: string) => {
    const folder = resolve(root, 'releases', id, revision)
    mkdirSync(folder, { recursive: true })
    writeFileSync(resolve(folder, 'worker.mjs'), worker)
    writeFileSync(resolve(folder, 'ui.mjs'), '')
    return { source: 'fixture', ref: revision, revision, manifest }
  }
  const registryFile = resolve(root, 'registry.json')
  writeFileSync(registryFile, JSON.stringify({ [id]: { enabled: false, release: release('a'.repeat(40)), previous: release('b'.repeat(40)), settings: {}, jobs: {} } }))
  const core = { request: async () => undefined, subscribe: () => () => {} }
  let runtime = new PluginRuntime(root, checkout, core)
  t.after(async () => {
    await runtime.stop()
    if (previousKeep === undefined) delete process.env.SR_PLUGIN_RECOVERY_COPIES
    else process.env.SR_PLUGIN_RECOVERY_COPIES = previousKeep
    rmSync(root, { recursive: true, force: true })
  })
  const tidied = async () => {
    await (runtime as unknown as { tidying?: { done: Promise<void> } }).tidying?.done
    assert.deepEqual(runtime.list()[0].errors, [])
    return runtime.list()[0].recovery!
  }
  const entry = () => JSON.parse(readFileSync(registryFile, 'utf8'))[id] as { generation: string; retired: string[] }
  const starts = async () => (await runtime.request(id, {}) as { data: number }).data
  const directories = () => readdirSync(resolve(root, 'data', id)).sort()

  runtime.start()
  await runtime.action({ id, action: 'enable' })
  // Each rollback switches the revision and interrupts the background work of the one before.
  for (let count = 0; count < 4; count++) await runtime.action({ id, action: 'rollback' })
  const second = () => execFileSync(process.execPath, ['--experimental-strip-types', '--input-type=module', '-e', `
    import { PluginRuntime } from ${JSON.stringify(resolve(checkout, 'frontend/server/plugins/runtime.ts'))}
    try { new PluginRuntime(${JSON.stringify(root)}, ${JSON.stringify(checkout)}, {}).start(); console.log('started') }
    catch (error) { console.log(error.message) }
  `], { encoding: 'utf8' })
  assert.match(second(), /locked/)
  const report = await tidied()
  assert.deepEqual([report.copies, report.recorded, report.unrecognised], [2, 2, []])
  assert.deepEqual(directories(), [entry().generation, ...entry().retired.slice(-2)].sort())
  assert.equal(await starts(), 5)

  await runtime.action({ id, action: 'rollback' })
  await tidied()
  assert.equal(await starts(), 6)
  assert.equal(directories().length, 3)

  // A restore replaces the registry entry. Its previous data becomes the newest recovery copy.
  const before = entry()
  await runtime.stop()
  const restored = 'restored-20261224120000'
  mkdirSync(resolve(root, 'data', id, restored))
  writeFileSync(resolve(root, 'registry.restored.json'), JSON.stringify({ [id]: { ...before, generation: restored, retired: ['elsewhere'] } }))
  runtime = new PluginRuntime(root, checkout, core)
  runtime.start()
  await tidied()
  assert.equal(entry().retired.at(-1), before.generation)
  assert.deepEqual(directories(), [restored, before.generation, before.retired.at(-1)!].sort())
  const found = await inspectWith(checkout)(resolve(root, 'data', id, before.generation))
  assert.deepEqual([Object.keys(found.files), found.problems], [['history.sqlite'], []])
})
