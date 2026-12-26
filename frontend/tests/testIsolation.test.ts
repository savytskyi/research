import assert from 'node:assert/strict'
import http from 'node:http'
import net from 'node:net'
import test from 'node:test'

// The network guard of tests/setup.ts: every form of Socket.connect is checked, including the pre-normalized
// arguments net.connect, http and fetch pass, and only literal loopback addresses count as loopback.
const refused = /Test isolation: refused/

test('external hosts are refused through net.connect, sockets and fetch', async () => {
  assert.throws(() => net.connect(443, '10.255.255.1'), refused)
  assert.throws(() => net.connect({ host: '10.255.255.1', port: 443 }), refused)
  assert.throws(() => new net.Socket().connect(443, '10.255.255.1'), refused)
  await assert.rejects(fetch('http://10.255.255.1/'), (error: Error) => refused.test(String(error.cause ?? error)))
  await assert.rejects(fetch('http://127.0.0.1.example.com/'), (error: Error) => refused.test(String(error.cause ?? error)))
})

test('broker ports are refused even on loopback', () => {
  assert.throws(() => net.connect(7496, '127.0.0.1'), /broker connection/)
})

test('loopback servers still work', async () => {
  const server = http.createServer((_request, response) => response.end('ok'))
  await new Promise<void>(done => server.listen(0, '127.0.0.1', done))
  try {
    const { port } = server.address() as net.AddressInfo
    assert.equal(await (await fetch(`http://127.0.0.1:${port}/`)).text(), 'ok')
    assert.equal(await (await fetch(`http://localhost:${port}/`)).text(), 'ok')
  } finally {
    server.close()
  }
})
