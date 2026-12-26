import assert from 'node:assert/strict'
import { createHash } from 'node:crypto'
import { mkdirSync, mkdtempSync, rmSync, symlinkSync, writeFileSync } from 'node:fs'
import { request } from 'node:http'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { demoServer } from '../server/demo.ts'

function fixture(t: test.TestContext) {
  const root = mkdtempSync(join(tmpdir(), 'demo-'))
  t.after(() => rmSync(root, { force: true, recursive: true }))
  const digest = createHash('sha256').update('Synthetic').digest('hex')
  writeFileSync(join(root, 'demo.html'), 'Synthetic')
  writeFileSync(join(root, 'demo-manifest.json'), JSON.stringify({ 'demo.html': digest }))
  return { root, digest }
}

test('demo only serves exact build outputs, independent of network, provider status or stored data', async t => {
  const { root } = fixture(t)
  for (const name of ['.env', 'positions.csv', 'snapshot.json', 'index.html']) {
    writeFileSync(join(root, name), 'private fixture')
  }
  const server = demoServer(root)
  t.after(() => {
    server.close()
  })
  await new Promise<void>(ready => server.listen(0, '127.0.0.1', ready))
  const address = server.address()
  assert.ok(address && typeof address !== 'string')
  const { port } = address
  const get = (path: string, method = 'GET') => new Promise<[number, string]>((done, fail) => {
    request({
      host: '127.0.0.1', port, path, method,
      headers: { 'X-Forwarded-For': '127.0.0.1', Origin: 'https://example.org' }
    }, res => {
      assert.equal(res.headers['access-control-allow-origin'], undefined)
      assert.equal(res.headers['cache-control'], 'no-store')
      assert.match(res.headers['content-security-policy'] ?? '', /frame-ancestors 'none'/)
      let data = ''
      res.on('data', chunk => {
        data += chunk
      })
      res.on('end', () => done([res.statusCode!, data]))
    }).on('error', fail).end()
  })
  assert.deepEqual(await get('/'), [200, 'Synthetic'])
  assert.deepEqual(await get('/', 'HEAD'), [200, ''])
  for (const path of [
    '/api/health', '/api/catalog', '/api/data-sources/settings', '/api/ibkr/status', '/api/storage',
    '/api/options/portfolio?source=live', '/api/eia/disabled', '/api/fred/disabled', '/api/charts',
    '/api/market-depth', '/api/recovery', '/api/sync-progress', '/api/market-pulse', '/oil/api/health',
    '/api/quantlab?symbol=%27%3B', '/api/unknown', '/demo-manifest.json', '/snapshot.json', '/positions.csv',
    '/index.html', '/.env', '/assets/../.env', '/%2e%2e/%2eenv', '/%00', '//api/catalog', '/demo.html?file=.env'
  ]) assert.deepEqual(await get(path), [404, ''], path)
  for (const path of ['/api/data-sources/sync', '/api/recovery', '/api/ibkr/import', '/api/options/portfolio/positions', '/']) {
    for (const method of ['POST', 'PATCH', 'DELETE', 'OPTIONS']) assert.deepEqual(await get(path, method), [405, ''])
  }
})

test('demo refuses missing, changed or linked assets at startup', t => {
  const { root, digest } = fixture(t)
  writeFileSync(join(root, 'demo.html'), 'changed')
  assert.throws(() => demoServer(root), /mismatch/)
  writeFileSync(join(root, 'demo-manifest.json'), '{}')
  assert.throws(() => demoServer(root), /Missing/)
  mkdirSync(join(root, 'licenses'))
  symlinkSync('../demo.html', join(root, 'licenses', 'notice'))
  writeFileSync(join(root, 'demo-manifest.json'), JSON.stringify({ 'licenses/notice': digest }))
  assert.throws(() => demoServer(root), /Invalid/)
  writeFileSync(join(root, 'demo-manifest.json'), JSON.stringify({ '../private': digest }))
  assert.throws(() => demoServer(root), /Invalid/)
})
