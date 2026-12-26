import assert from 'node:assert/strict'
import { mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { getEventListeners, once } from 'node:events'
import { createServer, type ServerResponse } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { test } from 'node:test'
import { createServer as createViteServer } from 'vite'
import { checkoutRoot } from '../server/checkoutRoot.ts'
import { python } from '../server/infra/pythonCli.ts'
import { until } from './until.ts'

const contents = (path: string) => readFile(path, 'utf8').catch((error: NodeJS.ErrnoException) => {
  if (error.code !== 'ENOENT') throw error
  return ''
})

test('HTTP disconnects stop a shared analytics CLI after the last subscriber leaves', async t => {
  // The cache key contains the current minute, so both requests must fall in the same one.
  t.mock.timers.enable({ apis: ['Date'], now: Date.now() })
  const root = await mkdtemp(join(tmpdir(), 'research-cancel-'))
  const fixture = join(root, 'python-fixture')
  const previous = process.env.PYTHON
  const interpreter = python(checkoutRoot)
  const quotedInterpreter = "'" + interpreter.replaceAll("'", "'\"'\"'") + "'"
  await writeFile(fixture, `#!/bin/sh
if [ "$2" = backend.storage ] && [ "$3" = routes ]; then
  exec ${quotedInterpreter} "$@"
fi
trap 'printf stopped > stopped; exit 0' TERM
printf '%s\n' "$$" >> workers
while :; do printf . >> beats; sleep 0.05; done
`, { mode: 0o700 })
  process.env.PYTHON = fixture
  const vite = await createViteServer({ configFile: false, server: { middlewareMode: true },
    optimizeDeps: { noDiscovery: true }, logLevel: 'silent' })
  t.after(() => vite.close())
  const { createLocalApi } = await vite.ssrLoadModule('/server/localApi.ts') as typeof import('../server/localApi.ts')
  const { storageLayout } = await vite.ssrLoadModule('/server/storage/storagePaths.ts') as typeof import('../server/storage/storagePaths.ts')
  await storageLayout(root)
  const api = createLocalApi(join(root, 'frontend'), '/', 'preview')
  const requests: { res: ServerResponse; signal: AbortSignal }[] = []
  const Controller = globalThis.AbortController
  const server = createServer((req, res) => {
    // handle() creates the request's controller synchronously. A read shared with it adds an abort listener.
    let signal: AbortSignal | undefined
    globalThis.AbortController = class extends Controller {
      constructor() {
        super()
        signal ??= this.signal
      }
    }
    try {
      void api.handle(req, res, () => res.end())
    } finally { globalThis.AbortController = Controller }
    requests.push({ res, signal: signal! })
  })
  t.after(async () => {
    if (previous === undefined) delete process.env.PYTHON
    else process.env.PYTHON = previous
    server.closeAllConnections()
    await new Promise<void>(resolve => server.close(() => resolve()))
    await rm(root, { force: true, recursive: true })
  })
  await new Promise<void>(resolve => server.listen(0, '127.0.0.1', resolve))
  const address = server.address()
  assert(address && typeof address !== 'string')
  const url = `http://127.0.0.1:${address.port}/api/market-signals/series?key=fixture`
  const first = new AbortController()
  const second = new AbortController()
  const a = assert.rejects(fetch(url, { signal: first.signal }), { name: 'AbortError' })
  const b = assert.rejects(fetch(url, { signal: second.signal }), { name: 'AbortError' })
  await until(() => requests.length === 2 && requests.every(({ signal }) => getEventListeners(signal, 'abort').length > 0))
  const beats = () => contents(join(root, 'beats')).then(text => text.length)
  await until(beats)
  const worker = await contents(join(root, 'workers'))
  // Either client may have arrived first.
  const left = Promise.race(requests.map(({ res }) => once(res, 'close')))
  first.abort()
  await a
  await left
  // The fixture handles SIGTERM between beats, so two more beats show that it received none.
  const seen = await beats()
  await until(beats, count => count >= seen + 2)
  assert.equal(await contents(join(root, 'stopped')), '')
  assert.equal(await contents(join(root, 'workers')), worker)
  assert.equal(process.kill(Number(worker), 0), true)
  second.abort()
  await b
  assert.equal(await until(() => contents(join(root, 'stopped'))), 'stopped')
})
