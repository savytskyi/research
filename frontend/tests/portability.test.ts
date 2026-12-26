import assert from 'node:assert/strict'
import { execFileSync } from 'node:child_process'
import { existsSync, mkdirSync, mkdtempSync, readFileSync, rmSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import test, { type TestContext } from 'node:test'
import { savedSetting } from '../server/infra/appSettings.ts'
import { setting } from '../server/infra/env.ts'
import { seal, settingsKey, unseal } from '../server/infra/sealed.ts'
import { portabilityRoutes } from '../server/operations/portability.ts'
import { readPreferences, savePreferences } from '../server/operations/uiPreferences.ts'
import { PluginRuntime } from '../server/plugins/runtime.ts'
import { mergePreferences } from '../src/lib/browserPreferences.ts'

const repo = resolve(import.meta.dirname, '../..')
function directory(t: TestContext) {
  const path = mkdtempSync(join(tmpdir(), 'sr-portability-'))
  t.after(() => rmSync(path, { recursive: true, force: true }))
  mkdirSync(join(path, 'state'))
  return path
}
const python = (root: string, code: string) => execFileSync(process.env.PYTHON ?? resolve(repo, '.venv/bin/python'), ['-c', code, root], {
  cwd: repo, encoding: 'utf8', env: { PATH: process.env.PATH, HOME: root },
}).trim()

test('credentials sealed by Python and Node are interchangeable', t => {
  const root = directory(t)
  python(root, 'import sys; from backend.common import app_settings as a; a.save("SR_INGEST_TOKEN", "from-pythön", sys.argv[1])')
  assert.equal(savedSetting(root, 'SR_INGEST_TOKEN'), 'from-pythön')
  const sealed = seal(settingsKey(root), 'plugin:x:y', 'from-nöde')
  assert.equal(python(root, `import sys; from backend.common import sealed as s; sys.stdout.reconfigure(encoding="utf-8"); print(s.unseal(s.load_key(sys.argv[1]), "plugin:x:y", ${JSON.stringify(sealed)}))`), 'from-nöde')
  assert.throws(() => unseal(settingsKey(root), 'another:name', sealed), /does not match/)
})

test('saved settings win over the environment, also when empty, cleared or unreadable', t => {
  const root = directory(t)
  process.env.IBKR_COLLECTION_MODE = 'remote'
  t.after(() => delete process.env.IBKR_COLLECTION_MODE)
  assert.equal(setting(root, 'IBKR_COLLECTION_MODE'), 'remote')
  const save = (entry: unknown) => writeFileSync(join(root, 'state/app_settings.json'), JSON.stringify({ version: 1, values: { IBKR_COLLECTION_MODE: entry } }))
  save({ value: 'local-only' })
  assert.equal(setting(root, 'IBKR_COLLECTION_MODE'), 'local-only')
  save({ value: '' })
  assert.equal(setting(root, 'IBKR_COLLECTION_MODE'), '')
  save({ cleared: true })
  assert.equal(setting(root, 'IBKR_COLLECTION_MODE'), '')
  writeFileSync(join(root, 'state/app_settings.json'), '{ broken')
  assert.equal(setting(root, 'IBKR_COLLECTION_MODE'), '')
})

test('a missing key is reported and never replaced', t => {
  const root = directory(t)
  assert.throws(() => settingsKey(root), /missing/)
  assert.equal(existsSync(join(root, 'state/settings.key')), false)
})

test('restored plugins are registered switched off, and secret settings are sealed', async t => {
  const checkout = directory(t)
  const root = directory(t)
  const manifest = { id: 'org.example.paper', name: 'Paper', settings: [{ id: 'token', label: 'Token', secret: true }], frontend: 'ui.mjs', jobs: [], pages: [] }
  const release = { source: 'git@example.org:x.git', ref: 'v1', revision: 'a'.repeat(40), manifest }
  const token = seal(settingsKey(checkout, true), 'plugin:org.example.paper:token', 'secret-value')
  writeFileSync(join(root, 'registry.restored.json'), JSON.stringify({
    'org.example.paper': { release, enabled: true, generation: 'restored-1', dataVersion: 1, settings: { token }, jobs: { run: { due: 1 } } },
  }))
  const runtime = new PluginRuntime(root, checkout, { request: async () => null, subscribe: () => () => {} } as never)
  runtime.start()
  t.after(() => runtime.stop())
  const [plugin] = runtime.list()
  assert.equal(plugin.enabled, false)
  assert.deepEqual(runtime.registrations(), [])
  assert.equal(existsSync(join(root, 'registry.restored.json')), false)
  await runtime.action({ action: 'configure', id: 'org.example.paper', settings: { token: 'another-secret' } })
  const saved = readFileSync(join(root, 'registry.json'), 'utf8')
  assert.ok(!saved.includes('another-secret'))
  const stored = JSON.parse(saved)['org.example.paper'].settings.token
  assert.equal(unseal(settingsKey(checkout), 'plugin:org.example.paper:token', stored), 'another-secret')
})

test('secret plugin settings from before encryption are encrypted at start', t => {
  const checkout = directory(t)
  const root = directory(t)
  const id = 'org.example.paper'
  const manifest = { id, name: 'Paper', settings: [{ id: 'token', label: 'Token', secret: true }, { id: 'mode', label: 'Mode' }], frontend: 'ui.mjs', jobs: [], pages: [] }
  const entry = {
    release: { source: 'git@example.org:x.git', ref: 'v1', revision: 'a'.repeat(40), manifest }, enabled: false, generation: 'g1',
    dataVersion: 1, settings: { token: 'plain-secret', mode: 'paper' }, jobs: { run: { due: 1 } },
  }
  writeFileSync(join(root, 'registry.json'), JSON.stringify({ [id]: entry }))
  const runtime = new PluginRuntime(root, checkout, { request: async () => null, subscribe: () => () => {} } as never)
  runtime.start()
  t.after(() => runtime.stop())
  const saved = JSON.parse(readFileSync(join(root, 'registry.json'), 'utf8'))[id]
  assert.equal(unseal(settingsKey(checkout), `plugin:${id}:token`, saved.settings.token), 'plain-secret')
  assert.deepEqual({ ...saved, settings: { ...saved.settings, token: 'plain-secret' } }, entry)
})

test('plugins cannot be enabled before the restored installation is released', async t => {
  const checkout = directory(t)
  const root = directory(t)
  const manifest = { id: 'org.example.paper', name: 'Paper', settings: [], frontend: 'ui.mjs', jobs: [], pages: [] }
  const release = { source: 'git@example.org:x.git', ref: 'v1', revision: 'a'.repeat(40), manifest }
  writeFileSync(join(root, 'registry.json'), JSON.stringify({
    'org.example.paper': { release, enabled: false, generation: 'g1', dataVersion: 1, settings: {}, jobs: {} },
  }))
  writeFileSync(join(checkout, 'state/restore_hold.json'), '{}')
  const runtime = new PluginRuntime(root, checkout, { request: async () => null, subscribe: () => () => {} } as never)
  runtime.start()
  t.after(() => runtime.stop())
  await assert.rejects(runtime.action({ action: 'enable', id: 'org.example.paper' }), /Resume collection/)
  assert.equal(runtime.list()[0].enabled, false)
})

class MemoryStorage {
  values = new Map<string, string>()
  get length() { return this.values.size }
  key(index: number) { return [...this.values.keys()][index] ?? null }
  getItem(key: string) { return this.values.get(key) ?? null }
  setItem(key: string, value: string) { this.values.set(key, value) }
  removeItem(key: string) { this.values.delete(key) }
  clear() { this.values.clear() }
}

test('browser preferences move to the server without losing values of another browser', t => {
  const root = directory(t)
  const known = (key: string) => key.startsWith('charts.')
  const first = new MemoryStorage()
  first.setItem('charts.saved.v1', '[1]')
  first.setItem('other-app', 'x')
  savePreferences(root, mergePreferences(first, readPreferences(root), known))
  assert.deepEqual(readPreferences(root), { 'charts.saved.v1': '[1]' })

  const second = new MemoryStorage()
  second.setItem('charts.saved.v1', '[2]')
  assert.deepEqual(mergePreferences(second, readPreferences(root), known), {})
  assert.equal(second.getItem('charts.saved.v1'), '[1]')
  assert.deepEqual(JSON.parse(second.getItem('preferences.before-sync')!), { 'charts.saved.v1': '[2]' })

  // A change the server never received is sent again instead of being overwritten.
  second.setItem('charts.saved.v1', '[3]')
  second.setItem('preferences.unsent', '["charts.saved.v1"]')
  assert.deepEqual(mergePreferences(second, readPreferences(root), known), { 'charts.saved.v1': '[3]' })
  assert.equal(second.getItem('charts.saved.v1'), '[3]')
  assert.throws(() => savePreferences(root, { '../x y': 'v' }), /Invalid preference/)
  assert.throws(() => savePreferences(root, { key: 1 }), /Invalid preference/)
})

test('the API passes passphrases on stdin and refuses unknown operations and paths', async t => {
  const root = directory(t)
  const calls: { args: string[]; input?: string }[] = []
  const allowed = { require: async () => {} } as unknown as Parameters<typeof portabilityRoutes>[1]
  const routes = portabilityRoutes(root, allowed, async (args, _cwd, input) => {
    calls.push({ args, input })
    return JSON.stringify({ directory: root })
  })
  const request = (body: unknown) => ({
    headers: { 'content-type': 'application/json' }, resume() {},
    async *iterator() { yield Buffer.from(JSON.stringify(body)) },
  })
  const invoke = (index: number, context: Record<string, unknown>) => (routes[index] as { handle: (c: unknown) => Promise<unknown> }).handle(context)
  const url = (query = '') => new URL(`http://localhost/api/portability${query}`)
  await invoke(0, { req: request({ action: 'passphrase', params: { passphrase: 'very private text' } }), method: 'POST', url: url(), ok: () => {} })
  assert.ok(!calls[0].args.join(' ').includes('private'))
  assert.match(calls[0].input!, /very private text/)
  await assert.rejects(invoke(0, { req: request({ action: '__proto__' }), method: 'POST', url: url(), ok: () => {} }), /Unknown operation/)
  for (const name of ['../state/settings.key', 'settings.key', 'research-config-1.zip/../x']) {
    await assert.rejects(invoke(2, { url: url(`?name=${encodeURIComponent(name)}`), res: {} }), /not found/)
  }
})
