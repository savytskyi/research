import assert from 'node:assert/strict'
import { scryptSync } from 'node:crypto'
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { createServer, get, type IncomingMessage } from 'node:http'
import type { AddressInfo } from 'node:net'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test, type TestContext } from 'node:test'
import { runInNewContext } from 'node:vm'
import { createServer as createViteServer, preview } from 'vite'

// Node's fetch always sends Sec-Fetch-Mode: cors, so a browser navigation needs a plain request.
async function navigate(url: URL) {
  const response = await new Promise<IncomingMessage>((ok, fail) => get(url, {
    headers: { 'Sec-Fetch-Site': 'cross-site', 'Sec-Fetch-Mode': 'navigate', 'Sec-Fetch-Dest': 'document' },
  }, ok).on('error', fail))
  let text = ''
  for await (const chunk of response.setEncoding('utf8')) text += chunk
  return { status: response.statusCode, headers: response.headers, text }
}

async function administered(t: TestContext, base: string) {
  const root = await mkdtemp(join(tmpdir(), 'research-administered-'))
  await mkdir(join(root, 'state'))
  const password = 'an administrator password'
  const salt = Buffer.alloc(16, 1)
  await writeFile(join(root, 'state/admin.json'), JSON.stringify({
    version: 1, kdf: 'scrypt', n: 1024, r: 8, p: 1, salt: salt.toString('base64'),
    hash: scryptSync(password, salt, 32, { N: 1024, r: 8, p: 1 }).toString('base64'),
  }))
  const vite = await createViteServer({ configFile: false, server: { middlewareMode: true, ws: false } })
  const { createLocalApi } = await vite.ssrLoadModule('/server/localApi.ts') as typeof import('../server/localApi.ts')
  const api = createLocalApi(join(root, 'frontend'), base, 'preview')
  const server = createServer((req, res) => void api.handle(req, res, () => res.writeHead(404).end()))
  await new Promise<void>(ok => server.listen(0, '127.0.0.1', ok))
  t.after(async () => {
    await new Promise(done => server.close(done))
    await vite.close()
    await rm(root, { recursive: true, force: true })
  })
  const origin = `http://127.0.0.1:${(server.address() as AddressInfo).port}`
  const signIn = await fetch(`${origin}${base}api/admin/session`, {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ password }),
  })
  return { origin, cookie: signIn.headers.get('set-cookie')!.split(';')[0] }
}

for (const base of ['/', '/oil/']) {
  test(`the preview API applies the write policy at ${base}`, async t => {
    const savedBase = process.env.SR_WEB_BASE
    process.env.SR_WEB_BASE = base
    t.after(() => {
      if (savedBase === undefined) delete process.env.SR_WEB_BASE
      else process.env.SR_WEB_BASE = savedBase
    })
    const dist = await mkdtemp(join(tmpdir(), 'research-preview-'))
    t.after(() => rm(dist, { recursive: true, force: true }))
    await writeFile(join(dist, 'index.html'), '<!doctype html>')
    const app = await preview({
      configFile: 'vite.config.ts',
      build: { outDir: dist },
      preview: { host: '127.0.0.1', port: 0 },
      logLevel: 'silent',
    })
    t.after(() => app.close())
    const { port } = app.httpServer.address() as AddressInfo
    const origin = `http://127.0.0.1:${port}`
    const post = (path: string, headers: HeadersInit, body = '{') =>
      fetch(origin + path, { method: 'POST', headers, body })

    const rejected = await post(`${base}api/events/expectations`, {
      Origin: 'https://other.example',
      'Content-Type': 'application/json',
    })
    assert.equal(rejected.status, 403)

    const sibling = await post('/api/options/portfolio/positions', {
      'Sec-Fetch-Site': 'same-site',
      'Content-Type': 'application/json',
    })
    assert.equal(sibling.status, 403)

    const wrongType = await post('/api/options/portfolio/positions', { Origin: origin, 'Content-Type': 'text/plain' })
    assert.equal(wrongType.status, 415)

    const invalid = await post(`${base}api/events/expectations`, { Origin: origin, 'Content-Type': 'application/json; charset=utf-8' })
    assert.equal(invalid.status, 400)
    assert.deepEqual(await invalid.json(), { error: 'Request body must be a JSON object' })

    const oversized = await post(`${base}api/events/expectations`, { 'Content-Type': 'application/json' },
      JSON.stringify({ note: 'é'.repeat(2100) }))
    assert.equal(oversized.status, 413)

    const progress = await fetch(origin + `${base}api/sync-progress`)
    assert.equal(progress.status, 200)
    assert.ok(Array.isArray((await progress.json()).runs))
    const progressPost = await post(`${base}api/sync-progress`, { Origin: origin, 'Content-Type': 'application/json' }, '{}')
    assert.equal(progressPost.status, 405)
    const invalidIntl = await fetch(origin + `${base}api/eia-international?id=../bad`)
    assert.equal(invalidIntl.status, 400)
    const equityRoute = await fetch(origin + '/api/equities/unknown')
    assert.equal(equityRoute.status, 404)
    assert.deepEqual(await equityRoute.json(), { error: 'Equities endpoint not found' })
    assert.equal((await fetch(origin + '/api/unknown')).status, 404)
    const guide = await fetch(origin + `${base}api/data-sources/guide`, { headers: { 'Accept-Encoding': 'gzip' } })
    assert.equal(guide.status, 200)
    assert.equal(guide.headers.get('content-encoding'), null)
    assert.ok((await guide.text()).length > 0)

    const worker = join(dist, 'broker-worker')
    const log = join(dist, 'broker-actions')
    const savedPython = process.env.PYTHON
    process.env.PYTHON = worker
    t.after(() => {
      if (savedPython === undefined) delete process.env.PYTHON
      else process.env.PYTHON = savedPython
    })
    await writeFile(worker, `#!${process.execPath}
const { appendFileSync, readFileSync } = require('node:fs')
const [, , , moduleName, action, arg] = process.argv
if (moduleName.endsWith('.equities.api')) {
  const [endpoint, body] = process.argv.slice(5)
  appendFileSync(${JSON.stringify(log)}, endpoint + '\\n')
  console.log(JSON.stringify({ status: 200, body: JSON.parse(body) }))
} else if (moduleName.endsWith('.saxo_auth')) {
  const payload = JSON.parse(readFileSync(0, 'utf8'))
  appendFileSync(${JSON.stringify(log)}, action + '\\n')
  const data = action === 'start' ? {
    ...payload, realm: 'sim', verifier: 'test-verifier', state: 'test-state',
    url: 'https://broker.example/authorize?state=test-state&redirect_uri=' + encodeURIComponent(payload.redirect),
  } : null
  if (action === 'finish' && (payload.code !== 'test-code' || payload.verifier !== 'test-verifier')) process.exit(1)
  console.log(JSON.stringify({ ok: true, data }))
} else if (moduleName.endsWith('.research_web')) {
  appendFileSync(${JSON.stringify(log)}, action + '\\n')
  console.log(JSON.stringify({ ok: true, data: JSON.parse(arg) }))
} else {
  process.exit(1)
}
`, { mode: 0o700 })
    const actions = async () => (await readFile(log, 'utf8').catch(error => {
      if (error.code !== 'ENOENT') throw error
      return ''
    })).trim().split('\n').filter(Boolean)

    const research = `${base}api/options/research/`
    const equity = `${base}api/equities/`
    const jsonHeaders = { Origin: origin, 'Content-Type': 'application/json' }
    const foreign = { ...jsonHeaders, Origin: 'https://other.example' }
    const chain = { instrument: '301', expiry: '2027-01-15', series: 'standard', minStrike: '10', maxStrike: '20' }
    for (const [path, body] of [
      [research + 'expirations', { instrument: '301', provider: 'ibkr' }],
      [research + 'chain', { ...chain, provider: 'saxo' }],
      [equity + 'instrument/refresh', { id: '301', days: '7' }],
      [equity + 'earnings/refresh', { id: '301', periodEnd: '2026-09-30' }],
    ] as const) {
      for (const method of ['GET', 'HEAD']) assert.equal((await fetch(origin + path, { method })).status, 405)
      assert.equal((await post(path, foreign, JSON.stringify(body))).status, 403)
      assert.equal((await post(path, { ...jsonHeaders, 'Sec-Fetch-Site': 'same-site' }, JSON.stringify(body))).status, 403)
      const request = await post(path, jsonHeaders, JSON.stringify(body))
      assert.equal(request.status, 200)
      assert.deepEqual(await request.json(), body)
    }
    for (const path of ['instrument?id=301&refresh=1', 'earnings?id=301&refresh=2026-09-30']) {
      assert.equal((await fetch(origin + equity + path)).status, 400)
    }
    assert.equal((await fetch(origin + research + 'chain-instruments', { headers: foreign })).status, 200)
    assert.deepEqual(await actions(), ['expirations', 'chain', 'instrument/refresh', 'earnings/refresh', 'chain-instruments'])

    // Connecting Saxo needs an administrator, so it runs in an installation that has a password.
    const { origin: saxoOrigin, cookie } = await administered(t, base)
    const saxoHeaders = { Origin: saxoOrigin, 'Content-Type': 'application/json' }
    const startSaxo = (headers: HeadersInit) => fetch(`${saxoOrigin}${base}api/saxo/auth/start`, {
      method: 'POST', headers, body: JSON.stringify({ appKey: 'test-app-key' }),
    })
    assert.equal((await startSaxo(saxoHeaders)).status, 401)
    assert.ok(!(await actions()).includes('start'))
    const start = await startSaxo({ ...saxoHeaders, Cookie: cookie })
    assert.equal(start.status, 200)
    const authorization = new URL((await start.json()).url)
    const callback = new URL(authorization.searchParams.get('redirect_uri')!)
    callback.search = new URLSearchParams({ state: 'test-state', code: 'test-code' }).toString()
    const complete = new URL(callback.pathname, callback)
    const finish = { state: 'test-state', code: 'test-code', cancelled: false }
    assert.equal((await fetch(complete, { method: 'POST', headers: foreign, body: JSON.stringify(finish) })).status, 403)
    assert.equal((await fetch(callback, { headers: { 'Sec-Fetch-Site': 'cross-site' } })).status, 403)
    const page = await navigate(callback)
    assert.equal(page.status, 200)
    assert.equal(page.headers['referrer-policy'], 'no-referrer')
    const html = page.text
    assert.ok(!html.includes('test-code'))
    assert.equal((await actions()).at(-1), 'start')
    const finishHeaders = { ...jsonHeaders, Origin: callback.origin }
    assert.equal((await fetch(complete, {
      method: 'POST', headers: finishHeaders, body: JSON.stringify({ ...finish, state: 'unknown' }),
    })).status, 400)
    let returned = ''
    await runInNewContext(html.match(/<script nonce="[^"]+">([\s\S]*)<\/script>/)![1], {
      URLSearchParams,
      location: { search: callback.search, pathname: callback.pathname, replace: (target: string) => { returned = target } },
      history: { replaceState: (_state: unknown, _unused: string, pathname: string) => assert.equal(pathname, callback.pathname) },
      fetch: (path: string, init: RequestInit) => fetch(new URL(path, callback), { ...init, headers: finishHeaders }),
    })
    assert.equal(returned, `${saxoOrigin}${base}settings/data-sources?saxo=connected`)
    const replay = await fetch(complete, { method: 'POST', headers: finishHeaders, body: JSON.stringify(finish) })
    assert.equal(replay.status, 400)
    assert.deepEqual((await actions()).slice(-2), ['start', 'finish'])
  })
}
