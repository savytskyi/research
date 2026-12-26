import assert from 'node:assert/strict'
import { scryptSync } from 'node:crypto'
import { execFileSync } from 'node:child_process'
import { mkdtempSync, mkdirSync, rmSync, writeFileSync } from 'node:fs'
import { createServer } from 'node:http'
import { tmpdir } from 'node:os'
import { resolve } from 'node:path'
import test from 'node:test'
import { createServer as createViteServer } from 'vite'
import { isPublished, validateSource } from '../server/plugins/source.ts'
import { readManifest } from '../server/plugins/manifest.ts'
import { PluginWorker } from '../server/plugins/worker.ts'
import { until } from './until.ts'

const id = 'org.test.synthetic'
const routeBase = '/api/plugins/v1/'
const manifest = {
  id, name: 'Synthetic', description: 'Fixture research', version: '1.0.0', apiVersion: 1,
  backend: { runtime: 'node', entry: 'worker.mjs' }, frontend: 'ui.mjs',
  pages: [{ id: 'samples', label: 'Samples', area: 'physical', section: 'physical', subject: 'shipping' }],
  jobs: [{ id: 'sample', intervalSeconds: 10 }], dataVersion: 1, readsDataVersions: [1, 2],
}
const worker = `
import { createInterface } from 'node:readline'
import { appendFileSync, readFileSync } from 'node:fs'
import { join } from 'node:path'
let file
const rows = () => {
  try { return readFileSync(file, 'utf8').trim().split('\\n').filter(Boolean) }
  catch (error) { if (error.code === 'ENOENT') return []; throw error }
}
for await (const line of createInterface({ input: process.stdin })) {
  const { id, method, params } = JSON.parse(line)
  let result
  switch (method) {
    case 'hello': file = join(params.dataDirectory, 'history'); result = { apiVersion: 1 }; break
    case 'health': result = { healthy: true, updates: { samples: rows().at(-1) } }; break
    case 'job': appendFileSync(file, params.scheduled + '\\n'); result = {}; break
    case 'request':
      if (params.path === '/crash') process.exit(44)
      result = { status: params.path === '/unavailable' ? 503 : 200, data: params.path === '/large' ? 'x'.repeat(3 * 1024 * 1024) : rows() }; break
  }
  console.log(JSON.stringify({ id, ok: true, result }))
}
`

test('GitHub source forms share revision validation', () => {
  assert.equal(validateSource('https://github.com/acme/plugin.git', 'v1.0.0'), 'https://github.com/acme/plugin.git')
  assert.equal(validateSource('git@github.com:acme/plugin.git', 'f'.repeat(40)), 'git@github.com:acme/plugin.git')
  assert.throws(() => validateSource('https://github.com/acme/plugin.git', 'refs/heads/main'))
  assert.equal(validateSource('https://github.com/acme/plugin', ''), 'https://github.com/acme/plugin')
  assert.throws(() => validateSource('https://github.com/acme/..', 'v1'))
  assert.throws(() => validateSource('https://secret@github.com/acme/plugin.git', 'v1'))
  assert.throws(() => validateSource('/tmp/a', 'v1'))
})

test('a late API reply does not terminate a responsive plugin', async t => {
  const root = mkdtempSync(resolve(tmpdir(), 'sr-plugin-late-'))
  writeFileSync(resolve(root, 'research-plugin.json'), JSON.stringify(manifest))
  writeFileSync(resolve(root, 'ui.mjs'), 'export function activate() { return {} }')
  // The reply to /slow leaves together with the next one.
  writeFileSync(resolve(root, 'worker.mjs'), worker.replace(
    "  console.log(JSON.stringify({ id, ok: true, result }))", `  if (params.path === '/slow') { late = id; continue }
  if (late) console.log(JSON.stringify({ id: late, ok: true, result }))
  late = undefined
  console.log(JSON.stringify({ id, ok: true, result }))`,
  ).replace('let file', 'let file, late'))
  const process = new PluginWorker(root, root, readManifest(root), {}, {
    request: async () => undefined, subscribe: () => () => {},
  })
  try {
    await process.ready
    t.mock.timers.enable({ apis: ['setTimeout'] })
    const slow = assert.rejects(process.request('request', { path: '/slow' }, 100), /Plugin request timed out/)
    t.mock.timers.tick(100)
    await slow
    assert.equal(process.error, undefined)
    assert.deepEqual(await process.request('request', { path: '/samples' }), { status: 200, data: [] })
    // A stall of this process: the timer fires before the waiting reply is read.
    const stalled = assert.rejects(process.request('health', {}, 100), /Plugin health timed out/)
    t.mock.timers.tick(100)
    await stalled
    assert.equal(process.error, undefined)
    assert.deepEqual(await process.request('health', {}), { healthy: true, updates: {} })
    // A worker that never answers is still replaced.
    const hung = assert.rejects(process.request('health', { path: '/slow' }, 100), /Plugin health timed out/)
    t.mock.timers.tick(100)
    await hung
    t.mock.timers.tick(100)
    assert.equal(process.error, 'Plugin health did not recover after timing out')
  } finally {
    t.mock.timers.reset()
    await process.stop()
    rmSync(root, { recursive: true, force: true })
  }
})

test('a commit counts as published only on the default branch or under a tag', async t => {
  const root = mkdtempSync(resolve(tmpdir(), 'sr-plugin-source-'))
  t.after(() => rmSync(root, { recursive: true, force: true }))
  const source = resolve(root, 'source')
  mkdirSync(source)
  const git = (...args: string[]) => execFileSync('git', args, { cwd: source, encoding: 'utf8' }).trim()
  const commit = (name: string) => {
    git('-c', 'user.email=test@example.test', '-c', 'user.name=Fixture', 'commit', '-q', '--allow-empty', '-m', name)
    return git('rev-parse', 'HEAD')
  }
  git('init', '-q', '-b', 'main')
  const first = commit('first')
  const head = commit('head')
  git('checkout', '-q', '--detach')
  const tagged = commit('tagged')
  git('tag', 'v2')
  const foreign = commit('pull request')
  git('update-ref', 'refs/pull/1/head', foreign)
  git('checkout', '-q', 'main')
  const published = await Promise.all([first, head, tagged, foreign].map(value => isPublished(root, source, value)))
  assert.deepEqual(published, [true, true, true, false])
})

test('plugin end to end lifecycle in opt-in trusted-local mode', async () => {
  const root = mkdtempSync(resolve(tmpdir(), 'sr-plugin-test-'))
  const development = resolve(root, 'development')
  const checkout = resolve(root, 'checkout')
  const repository = resolve(development, 'example')
  mkdirSync(repository, { recursive: true })
  mkdirSync(checkout)
  const git = (...args: string[]) => execFileSync('git', args, { cwd: repository, encoding: 'utf8' }).trim()
  git('init', '-q')
  git('config', 'user.email', 'test@example.test')
  git('config', 'user.name', 'Plugin fixture')
  function commit(tag: string, value: object, service = worker, bundle = 'export function activate() { return {} }') {
    writeFileSync(resolve(repository, 'research-plugin.json'), JSON.stringify(value))
    writeFileSync(resolve(repository, 'worker.mjs'), service)
    writeFileSync(resolve(repository, 'ui.mjs'), bundle)
    git('add', '.')
    git('commit', '-qm', tag)
    git('tag', tag)
    return git('rev-parse', 'HEAD')
  }
  const first = commit('v1', manifest)
  const second = commit('v2', { ...manifest, version: '1.1.0', dataVersion: 2 })
  commit('bad-core', { ...manifest, apiVersion: 2 })
  commit('bad-build', manifest, worker, '//# sourceMappingURL=private.map')
  commit('bad-start', { ...manifest, version: '1.2.0' }, 'process.exit(1)')
  // A pull request head: the source serves it, but none of its branches or tags contain it.
  git('checkout', '-q', '--detach', second)
  const foreign = commit('foreign', { ...manifest, version: '9.0.0', dataVersion: 2 })
  git('update-ref', 'refs/pull/1/head', foreign)
  git('tag', '-d', 'foreign')
  git('config', 'uploadpack.allowAnySHA1InWant', 'true')
  git('checkout', '--detach', first)
  git('checkout', '-b', 'fixture-default')
  const fixtureConfig = [
    `SR_PLUGIN_ROOT=${resolve(root, 'runtime')}`, `SR_PLUGIN_DEV_ROOT=${development}`,
  ]
  function configure(trusted: boolean) {
    writeFileSync(resolve(checkout, '.env'), [...fixtureConfig, `SR_PLUGIN_TRUSTED_LOCAL=${trusted ? '1' : ''}`].join('\n'))
  }
  configure(false)
  const password = 'an administrator password'
  mkdirSync(resolve(checkout, 'state'), { recursive: true })
  const salt = Buffer.alloc(16, 1)
  writeFileSync(resolve(checkout, 'state/admin.json'), JSON.stringify({
    version: 1, kdf: 'scrypt', n: 1024, r: 8, p: 1, salt: salt.toString('base64'),
    hash: scryptSync(password, salt, 32, { N: 1024, r: 8, p: 1 }).toString('base64'),
  }))

  const vite = await createViteServer({ configFile: false, server: { middlewareMode: true, ws: false } })
  const { createLocalApi } = await vite.ssrLoadModule('/server/localApi.ts') as typeof import('../server/localApi.ts')
  async function serve() {
    const api = createLocalApi(resolve(checkout, 'frontend'), '/oil/', 'preview')
    const stop = api.start()
    const server = createServer((req, res) => void api.handle(req, res, () => res.writeHead(404).end()))
    await new Promise<void>(ok => server.listen(0, '127.0.0.1', ok))
    const { port } = server.address() as { port: number }
    return {
      async close() {
        await new Promise<void>((ok, fail) => server.close(error => error ? fail(error) : ok()))
        await stop()
      },
      signIn: (value: string) => fetch(`http://127.0.0.1:${port}/oil/api/admin/session`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ password: value }),
      }),
      request: (path: string, headers?: Record<string, string>, body?: object) => fetch(`http://127.0.0.1:${port}/oil${routeBase}${path}`, {
        method: body ? 'POST' : 'GET', headers: { ...(body ? { 'Content-Type': 'application/json' } : {}), ...headers },
        body: body && JSON.stringify(body),
      }),
    }
  }

  let app = await serve()
  try {
    let cookie = ''
    const signIn = async () => {
      const response = await app.signIn(password)
      assert.equal(response.status, 200)
      cookie = response.headers.get('set-cookie')!.split(';')[0]
    }
    const action = (action: string, extra?: object) => app.request('admin', { cookie }, { action, id, ...extra })
    const bundle = (revision: string, headers?: Record<string, string>) => app.request(`${id}/bundle/${revision}`, headers)
    const rows = async () => {
      const response = await app.request(`${id}/data/samples`)
      return response.ok ? response.json() as Promise<string[]> : []
    }
    const actions = ['install', 'upgrade', 'check', 'enable', 'disable', 'configure', 'rollback', 'uninstall']
    const forged = { 'x-forwarded-for': '127.0.0.1', cookie: 'sr_plugin_session=admin' }
    assert.deepEqual(await (await app.request('registry')).json(), { available: false, role: null, plugins: [] })
    assert.equal((await app.request('admin', forged)).status, 403)
    for (const action of actions) {
      assert.equal((await app.request('admin', forged, { action, id })).status, 403)
    }
    assert.equal((await app.request(`${id}/data/samples`, forged, {})).status, 403)
    assert.equal((await bundle(first, forged)).status, 403)
    await app.close()
    configure(true)
    app = await serve()

    const registry = await app.request('registry')
    assert.deepEqual(await registry.json(), { available: true, role: 'admin', plugins: [] })
    assert.equal(registry.headers.has('set-cookie'), false)
    const oldSession = await app.request('session', undefined, {})
    assert.equal(oldSession.status, 404)
    assert.equal(oldSession.headers.has('set-cookie'), false)
    for (const action of actions) {
      assert.equal((await app.request('admin', { origin: 'https://example.test' }, { action, id })).status, 403)
      assert.equal((await app.request('admin', { 'sec-fetch-site': 'same-site' }, { action, id })).status, 403)
      assert.equal((await app.request('admin', { 'Content-Type': 'text/plain' }, { action, id })).status, 415)
    }
    assert.equal((await bundle(first)).status, 404)
    for (const name of ['install', 'enable', 'configure', 'uninstall', 'verify-copies', 'clean-copies']) assert.equal((await action(name)).status, 401)
    for (const name of ['upgrade', 'rollback']) assert.equal((await action(name, { revision: second, approved: true })).status, 409)
    assert.equal((await app.signIn('wrong')).status, 403)
    await signIn()
    for (const revision of ['missing', 'bad-core', 'bad-build']) {
      assert.equal((await action('install', { source: repository, revision, approved: true })).status, 409)
    }
    const installed = await action('install', { source: repository, approved: true })
    assert.equal(installed.status, 200, await installed.clone().text())
    const [release] = await installed.json()
    assert.equal(release.revision, first)
    assert.equal(release.ref, first)
    assert.equal((await action('upgrade', { approved: true })).status, 409)
    assert.equal((await bundle(first)).status, 404)
    assert.equal((await action('enable')).status, 200)
    const code = await bundle(first)
    assert.equal(code.status, 200)
    assert.match(code.headers.get('cache-control')!, /no-store/)
    assert.equal((await app.request(`${id}/data/samples`, { 'sec-fetch-site': 'cross-site' }, {})).status, 403)
    assert.equal((await app.request(`${id}/data/samples`, undefined, {})).status, 200)
    const large = await app.request(`${id}/data/large`)
    assert.equal(large.status, 200)
    assert.equal((await large.json() as string).length, 3 * 1024 * 1024)
    const initial = await until(rows, value => value.length > 0)
    const backend = async () => (await (await app.request('admin')).json())[0].backend
    assert.equal((await app.request(`${id}/data/unavailable`)).status, 503)
    assert.equal(await backend(), 'unavailable')
    const concurrent = await Promise.all([
      app.request(`${id}/data/large`),
      app.request(`${id}/data/samples`),
    ])
    assert.equal((await concurrent[0].json() as string).length, 3 * 1024 * 1024)
    assert(concurrent[1].ok)
    assert.equal(await backend(), 'healthy')

    // Changing the version of an installed plugin needs no sign-in.
    cookie = ''
    assert.equal((await action('check', { revision: 'v2' })).status, 200)
    assert.equal((await action('upgrade', { revision: 'bad-start', approved: true })).status, 409)
    await until(rows, value => initial.every(item => value.includes(item)))
    const rejected = await action('upgrade', { revision: foreign, approved: true })
    assert.equal(rejected.status, 409)
    assert.match(await rejected.text(), /default branch or under a tag/)
    assert.equal((await action('upgrade', { revision: second, approved: true })).status, 200)
    assert.equal((await bundle(first)).status, 404)
    assert.equal((await bundle(second)).status, 200)
    assert.equal((await action('rollback')).status, 200)
    assert.equal((await bundle(first)).status, 200)
    assert.equal((await app.request(`${id}/data/crash`)).status, 503)
    await until(rows, value => initial.every(item => value.includes(item)))

    await app.close()
    app = await serve()
    assert.equal((await action('uninstall')).status, 401)
    await signIn()
    const restored = await until(rows, value => initial.every(item => value.includes(item)))
    assert.equal(new Set(restored).size, restored.length)
    assert.equal((await action('disable')).status, 200)
    assert.equal((await bundle(first)).status, 404)
    assert.equal((await action('enable')).status, 200)
    assert.equal((await action('uninstall')).status, 200)
    assert.equal((await bundle(first)).status, 404)
    assert.equal((await action('install', { source: repository, revision: 'v1', approved: true })).status, 200)
    assert.equal((await action('enable')).status, 200)
    const recovered = await rows()
    assert(restored.every(item => recovered.includes(item)))
    assert.equal(new Set(recovered).size, recovered.length)
  } finally {
    await app.close()
    await vite.close()
    rmSync(root, { recursive: true, force: true })
  }
})
