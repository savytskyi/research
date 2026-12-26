import assert from 'node:assert/strict'
import { resolve } from 'node:path'
import test from 'node:test'
import { clearOptionsAnalyticsCache, loadOptionsAnalytics } from '../server/options/optionsAnalytics.ts'
import { matchesRoute, routeMethodError, type Route } from '../server/routes/types.ts'

const FRONTEND_ROOT = resolve(import.meta.dirname, '..')

test('routeMethodError rejects mismatched methods with 405 even without methodError', () => {
  const routes: Route[] = [
    { path: '/api/data-sources/sync', method: 'POST', handle: () => {} },
    { path: '/api/data-sources', method: 'GET', handle: () => {} },
    { path: '/api/quantlab', method: 'GET', methodError: 'QuantLab supports GET only', handle: () => {} },
    { prefix: '/api/macro/', method: 'GET', handle: () => {} },
  ]
  const find = (path: string) => routes.find(route => matchesRoute(route, path))

  assert.equal(routeMethodError(find('/api/data-sources/sync'), 'GET'), 'Method not allowed')
  assert.equal(routeMethodError(find('/api/data-sources/sync'), 'POST'), null)
  assert.equal(routeMethodError(find('/api/data-sources'), 'POST'), 'Method not allowed')
  assert.equal(routeMethodError(find('/api/macro/yields'), 'POST'), 'Method not allowed')
  assert.equal(routeMethodError(find('/api/quantlab'), 'POST'), 'QuantLab supports GET only')
  assert.equal(routeMethodError(find('/api/eia/wti'), 'GET'), null)
})

test('loadOptionsAnalytics late rejection does not evict a newer cached entry', async () => {
  clearOptionsAnalyticsCache()
  let firstStarted!: () => void
  const started = new Promise<void>(ok => {
    firstStarted = ok
  })
  let rejectFirst!: (error: Error) => void
  const first = loadOptionsAnalytics(
    FRONTEND_ROOT,
    'futures',
    new URLSearchParams({ symbol: 'CL' }),
    () => {
      firstStarted()
      return new Promise<string>((_, reject) => {
        rejectFirst = reject
      })
    }
  )
  await started
  clearOptionsAnalyticsCache()
  let calls = 0
  const second = await loadOptionsAnalytics(
    FRONTEND_ROOT,
    'futures',
    new URLSearchParams({ symbol: 'CL' }),
    async () => {
      calls++
      return JSON.stringify({ ok: true, data: { futures: ['CLZ26'] } })
    }
  )
  rejectFirst(new Error('late failure'))
  await assert.rejects(first, /late failure/)
  const third = await loadOptionsAnalytics(
    FRONTEND_ROOT,
    'futures',
    new URLSearchParams({ symbol: 'CL' }),
    async () => {
      calls++
      return JSON.stringify({ ok: true, data: { futures: ['CLF27'] } })
    }
  )
  assert.equal(calls, 1)
  assert.deepEqual(third, second)
  clearOptionsAnalyticsCache()
})
