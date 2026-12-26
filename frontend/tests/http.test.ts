import assert from 'node:assert/strict'
import { afterEach, mock, test } from 'node:test'

import { cachedJson, fetchJson, withTimeout } from '../src/lib/http.ts'

function respond(status: number, body: string) {
  mock.method(globalThis, 'fetch', async () => new Response(body, { status, headers: { 'Content-Type': 'application/json' } }))
}

afterEach(() => mock.restoreAll())

test('a successful response returns its JSON and passes the request options to fetch', async () => {
  respond(200, '{"value":1}')
  assert.deepEqual(await fetchJson('/api/x', { cache: 'no-store', failure: 'unused' }), { value: 1 })
  const [, init] = (globalThis.fetch as unknown as { mock: { calls: { arguments: [string, RequestInit] }[] } }).mock.calls[0].arguments
  assert.deepEqual(init, { cache: 'no-store' })
})

test('a failed response throws the server error, then the caller message, then the status', async () => {
  respond(503, '{"error":"Storage busy"}')
  await assert.rejects(fetchJson('/api/x', { failure: 'Pricing unavailable' }), { message: 'Storage busy' })
  respond(500, '<html>Bad gateway</html>')
  await assert.rejects(fetchJson('/api/x', { failure: 'Pricing unavailable' }), { message: 'Pricing unavailable' })
  respond(404, '{}')
  await assert.rejects(fetchJson('/api/x', { failure: status => `Events request failed: ${status}` }), { message: 'Events request failed: 404' })
  respond(502, '')
  await assert.rejects(fetchJson('/api/x'), { message: 'Request failed: 502' })
})

test('a pending read stays shared until completion and then starts its freshness window', async () => {
  let now = 100
  mock.method(Date, 'now', () => now)
  let complete!: (response: Response) => void
  const fetch = mock.method(globalThis, 'fetch', () => new Promise<Response>(resolve => {
    complete = resolve
  }))
  const get = cachedJson({ ttlMs: 100, maxEntries: 2 })
  const first = get('/api/history')
  now += 1_000
  assert.equal(get('/api/history'), first)
  await Promise.resolve()
  complete(new Response('{"value":1}'))
  assert.deepEqual(await first, { value: 1 })
  assert.equal(get('/api/history'), first)
  now += 100
  const next = get('/api/history')
  await Promise.resolve()
  complete(new Response('{"value":2}'))
  assert.deepEqual(await next, { value: 2 })
  assert.equal(fetch.mock.callCount(), 2)
})

test('an aborted caller leaves the shared fetch running for another caller', async () => {
  let complete!: (response: Response) => void
  const fetch = mock.method(globalThis, 'fetch', (_url: string, _init: RequestInit) =>
    new Promise<Response>(resolve => {
    complete = resolve
  }))
  const get = cachedJson({ ttlMs: 100, maxEntries: 2 })
  const first = new AbortController()
  const second = new AbortController()
  const dropped = get('/api/history', first.signal)
  const needed = get('/api/history', second.signal)
  first.abort()
  await assert.rejects(dropped, { name: 'AbortError' })
  assert.equal(fetch.mock.calls[0].arguments[1].signal?.aborted, false)
  await Promise.resolve()
  complete(new Response('{"value":1}'))
  assert.deepEqual(await needed, { value: 1 })
  assert.equal(fetch.mock.callCount(), 1)
})

test('the last caller aborts transport and an abandoned response cannot replace a new entry', async () => {
  const finishes: Array<(response: Response) => void> = []
  const fetch = mock.method(globalThis, 'fetch', (_url: string, _init: RequestInit) =>
    new Promise<Response>(resolve => finishes.push(resolve)))
  const get = cachedJson({ ttlMs: 10_000, maxEntries: 2 })
  const controller = new AbortController()
  const dropped = get('/api/history', controller.signal)
  await Promise.resolve()
  controller.abort()
  await assert.rejects(dropped, { name: 'AbortError' })
  await assert.rejects(get('/unused', controller.signal), { name: 'AbortError' })
  assert.equal(fetch.mock.callCount(), 1)
  assert.equal(fetch.mock.calls[0].arguments[1].signal?.aborted, true)
  const current = get('/api/history')
  await Promise.resolve()
  finishes[0](new Response('{"value":1}'))
  finishes[1](new Response('{"value":2}'))
  assert.deepEqual(await current, { value: 2 })
  assert.equal(get('/api/history'), current)
})

test('shared reads retry failures and evict the least recently used URL', async () => {
  const fetch = mock.method(globalThis, 'fetch', async () => new Response('{}'))
  fetch.mock.mockImplementationOnce(async () => new Response('', { status: 503 }))
  const get = cachedJson({ ttlMs: 60_000, maxEntries: 2, failure: 'Unavailable' })
  await assert.rejects(get('/a'), /Unavailable/)
  await get('/a')
  await get('/b')
  await get('/a')
  await get('/c')
  await get('/b')
  assert.equal(fetch.mock.callCount(), 5)
})

test('caller cancellation and the deadline independently abort a timed request', async () => {
  const parent = new AbortController()
  const combined = withTimeout(60_000, parent.signal)
  parent.abort()
  assert.equal(combined.reason, parent.signal.reason)

  const waiting = new AbortController()
  const deadline = withTimeout(1, waiting.signal)
  await new Promise<void>(resolve => {
    const keepAlive = setInterval(() => undefined, 1_000)   // the deadline's own timer does not keep the process alive
    deadline.addEventListener('abort', () => {
      clearInterval(keepAlive)
      resolve()
    }, { once: true })
  })
  assert.equal(deadline.reason?.name, 'TimeoutError')
  assert.equal(waiting.signal.aborted, false)
})

test('a read canceled before dispatch does not issue a fetch', async () => {
  const fetch = mock.method(globalThis, 'fetch', async () => new Response('{}'))
  const get = cachedJson({ ttlMs: 100, maxEntries: 2 })
  const caller = new AbortController()
  const result = get('/api/history', caller.signal)
  caller.abort()
  await assert.rejects(result, { name: 'AbortError' })
  assert.equal(fetch.mock.callCount(), 0)
})
