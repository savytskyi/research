import { createReadCache } from '../shared/lib/readCache.ts'
import assert from 'node:assert/strict'
import { test } from 'node:test'
import { loadSeasonality } from '../server/markets/seasonality.ts'
import { HttpRequestError } from '../server/infra/httpRequest.ts'
import { NotPublishedError } from '../server/infra/notPublished.ts'
import { loadPricing } from '../server/markets/pricing.ts'
import { EventsApiError, eventsRequest } from '../server/research/events.ts'
import { OptionsApiError } from '../server/options/optionsAnalytics.ts'
import { routeMethodError } from '../server/routes/types.ts'

test('createReadCache refreshes recency (LRU) and evicts rejected promises', async () => {
  const cache = createReadCache<number>({ maxEntries: 2 })
  let calls = 0
  const load = (n: number) => async () => {
    calls += 1
    return n
  }
  assert.equal(await cache('a', load(1)), 1)
  assert.equal(await cache('b', load(2)), 2)
  // Touch 'a' so 'b' becomes least-recently-used.
  assert.equal(await cache('a', load(99)), 1)
  assert.equal(calls, 2)
  // Adding 'c' evicts 'b', keeping 'a'.
  assert.equal(await cache('c', load(3)), 3)
  assert.equal(await cache('a', load(99)), 1)
  assert.equal(calls, 3)
  // A rejected promise is removed so a subsequent call retries.
  await assert.rejects(
    cache('bad', async () => {
      throw new Error('boom')
    }),
    /boom/
  )
  assert.equal(await cache('bad', load(4)), 4)
  assert.equal(calls, 4)
})

test('loadSeasonality isolates cache keys by root and preserves HTTP status codes', async () => {
  let runs = 0
  const runner = async (_args: string[], root: string) => {
    runs += 1
    return JSON.stringify({ ok: true, data: { root } })
  }
  const first = await loadSeasonality('/tmp/root-a-nonexistent', null, runner)
  const second = await loadSeasonality('/tmp/root-b-nonexistent', null, runner)
  assert.deepEqual(first, { root: '/tmp/root-a-nonexistent' })
  assert.deepEqual(second, { root: '/tmp/root-b-nonexistent' })
  assert.equal(runs, 2)

  await assert.rejects(
    loadSeasonality('/tmp/root-c-nonexistent', 2020, async () => JSON.stringify({ ok: false, status: 400, error: 'bad year' })),
    (err: unknown) => err instanceof HttpRequestError && err.status === 400 && err.message === 'bad year'
  )
})

test('server contract regressions: typed 503 pricing, independent EventsApiError, default GET enforcement', async () => {
  await assert.rejects(
    loadPricing('/tmp/nonexistent-pricing-root'),
    (err: unknown) => err instanceof NotPublishedError
  )
  assert.throws(
    () => eventsRequest('GET', '/api/events/unknown', new URLSearchParams()),
    (err: unknown) => err instanceof EventsApiError && !(err instanceof OptionsApiError) && err.status === 404
  )
  const readRoute = { path: '/api/sync-progress', handle: () => undefined }
  assert.equal(routeMethodError(readRoute, 'GET'), null)
  assert.equal(routeMethodError(readRoute, 'HEAD'), null)
  assert.equal(routeMethodError(readRoute, 'POST'), 'Method not allowed')
  const multiRoute = { path: '/api/events/x', methods: 'ANY' as const, handle: () => undefined }
  assert.equal(routeMethodError(multiRoute, 'POST'), null)
})
