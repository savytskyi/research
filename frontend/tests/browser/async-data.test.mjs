import assert from 'node:assert/strict'
import { test } from 'node:test'
import { chromium } from 'playwright'
import { createServer, preview } from 'vite'
import { fixturePage } from './fixturePage.mjs'

const fixture = `
import { createElement, useLayoutEffect, useState } from 'react'
import { createRoot } from 'react-dom/client'
import { useApi } from '/src/hooks/useApi.ts'
import { api } from '/src/lib/api.ts'

window.calls = []
window.commits = []
function Test() {
  const [selection, select] = useState('A')
  const [refreshKey, refresh] = useState(0)
  window.select = select
  window.refresh = () => refresh(x => x + 1)
  const state = useApi(signal => new Promise((resolve, reject) => {
    window.calls.push({ selection, signal, resolve, reject })
  }), [selection], { refreshKey })
  useLayoutEffect(() => { window.commits.push({ selection, ...state }) })
  return createElement('output', null, state.data ?? state.error ?? 'Loading')
}

function SupplyDemand() {
  const [country, select] = useState('US')
  const [vintage, setVintage] = useState(null)
  window.choose = select
  window.asOf = setVintage
  const { data } = useApi(signal => api.supplyDemandCountry(country, vintage, signal), [country, vintage])
  return createElement('output', null, data?.label ?? 'Loading')
}

const root = createRoot(document.getElementById('root'))
window.unmount = () => root.unmount()
root.render(createElement(location.search ? SupplyDemand : Test))
`

test('request changes hide previous data on the first commit and refreshes retain current data', async t => {
  const server = await createServer({
    configFile: false,
    optimizeDeps: { noDiscovery: true, include: ['react', 'react-dom/client'] },
    server: { host: '127.0.0.1', port: 0, hmr: false },
    plugins: [{
      name: 'async-data-fixture',
      configureServer(server) {
        server.middlewares.use('/async-data.html', (_req, res) => {
          res.setHeader('content-type', 'text/html')
          res.end('<div id="root"></div><script type="module" src="/async-data-fixture.js"></script>')
        })
      },
      resolveId: id => id === '/async-data-fixture.js' ? id : undefined,
      load: id => id === '/async-data-fixture.js' ? fixture : undefined,
    }],
  })
  t.after(() => server.close())
  await server.listen()
  const origin = `http://127.0.0.1:${server.httpServer.address().port}`
  const browser = await chromium.launch()
  t.after(() => browser.close())
  const page = await fixturePage(browser, origin)
  await page.goto(`${origin}/async-data.html`)
  await page.waitForFunction(() => window.calls.length === 1)
  await page.evaluate(() => window.calls[0].resolve('A snapshot'))
  await page.waitForFunction(() => document.querySelector('output').textContent === 'A snapshot')

  await page.evaluate(() => window.refresh())
  await page.waitForFunction(() => window.calls.length === 2)
  assert.deepEqual(await page.evaluate(() => window.commits.at(-1)), {
    selection: 'A', data: 'A snapshot', error: null, loading: false, refreshing: true,
  })
  await page.evaluate(() => window.calls[1].reject(new Error('Refresh failed')))
  await page.waitForFunction(() => window.commits.at(-1).error === 'Refresh failed')
  assert(await page.evaluate(() => window.calls[1].signal.aborted))
  assert.equal(await page.locator('output').textContent(), 'Refresh failed')

  await page.evaluate(() => window.select('B'))
  await page.waitForFunction(() => window.calls.length === 3)
  assert.deepEqual(await page.evaluate(() => window.commits.find(result => result.selection === 'B')), {
    selection: 'B', data: null, error: null, loading: true, refreshing: false,
  })
  await page.evaluate(() => window.select('C'))
  await page.waitForFunction(() => window.calls.length === 4)
  assert(await page.evaluate(() => window.calls[2].signal.aborted))
  await page.evaluate(() => window.calls[3].resolve('C snapshot'))
  await page.waitForFunction(() => document.querySelector('output').textContent === 'C snapshot')
  await page.evaluate(() => window.calls[2].resolve('Late B snapshot'))
  assert.equal(await page.locator('output').textContent(), 'C snapshot')

  await page.evaluate(() => window.refresh())
  await page.waitForFunction(() => window.calls.length === 5)
  await page.evaluate(() => window.unmount())
  assert(await page.evaluate(() => window.calls[4].signal.aborted))

  // A cancellation from the loader settles quietly even if the hook's controller is still active.
  await page.reload()
  await page.waitForFunction(() => window.calls.length === 1)
  await page.evaluate(() => window.calls[0].reject(new DOMException('Canceled', 'AbortError')))
  await page.waitForFunction(() => window.commits.at(-1).loading === false)
  assert.equal(await page.evaluate(() => window.commits.at(-1).error), null)

  // Exercise the real cached API wrapper with country and as-of query parameters.
  let oldRequest
  await page.route('**/api/supply-demand/country?*', route => {
    const params = new URL(route.request().url()).searchParams
    const label = [params.get('country'), params.get('as_of')].filter(Boolean).join(' ')
    if (label === 'GB') { oldRequest = route; return }
    return route.fulfill({ json: { label } })
  })
  await page.goto(`${origin}/async-data.html?supply-demand`)
  await page.waitForFunction(() => document.querySelector('output')?.textContent === 'US')
  const gb = page.waitForRequest(request => request.url().endsWith('country=GB'))
  await page.evaluate(() => window.choose('GB'))
  await gb
  assert.equal(await page.locator('output').textContent(), 'Loading')
  const abandoned = page.waitForEvent('requestfailed', request => request.url().endsWith('country=GB'))
  await page.evaluate(() => window.asOf('2025-01-03'))
  await abandoned
  await page.waitForFunction(() => document.querySelector('output')?.textContent === 'GB 2025-01-03')
  await oldRequest?.abort().catch(() => undefined)
})

test('research pages switch request identity without showing previous results', { timeout: 60_000 }, async t => {
  const server = await preview({
    configFile: false,
    preview: { host: '127.0.0.1', port: 0 },
  })
  const origin = `http://127.0.0.1:${server.httpServer.address().port}`
  let browser
  t.after(async () => {
    await browser?.close()
    await server.close()
  })
  browser = await chromium.launch()
  const page = await fixturePage(browser, origin)
  const exceptions = []
  page.on('pageerror', error => exceptions.push(error.message))
  const vintages = ['2025-01', '2025-02', '2025-03']
  const pending = new Map()
  function waitForRoute(key) {
    if (!pending.has(key)) pending.set(key, Promise.withResolvers())
    return pending.get(key).promise
  }
  function hold(key, route) {
    void waitForRoute(key)
    pending.get(key).resolve(route)
  }
  await page.route('**/*', route => {
    const url = new URL(route.request().url())
    const { pathname, searchParams } = url
    if (!pathname.startsWith('/api/')) return route.fallback()
    if (pathname === '/api/supply-demand/overview') {
      hold(searchParams.get('as_of'), route)
      return
    }
    if (pathname === '/api/market-structure/overview') return route.fulfill({ json: {
      interpretation: { reading: { reading: 'unknown' }, notes: [] },
      matrix_summary: { overall: 'neutral', counts: { agree: 0, disagree: 0, neutral: 0, unavailable: 0 } },
      curve: { products: [] }, spreads: [{ id: 'cl1_cl2', label: 'CL1–CL2', rows: [] }, { id: 'cl1_cl6', label: 'CL1–CL6', rows: [] }],
      matrix: [], gaps: [], problems: [], sources: [], generated_at: '2025-03-01',
    } })
    if (pathname === '/api/market-structure/spread') {
      const id = searchParams.get('id')
      if (id === 'cl1_cl6') {
        hold(id, route)
        return
      }
      return route.fulfill({ json: { spread: { unit: 'USD/barrel' }, row: { reason: 'Two-month fixture result' },
        distributions: {}, bases: [], seasonality: [], note: 'Two-month fixture note' } })
    }
    if (pathname === '/api/steo') {
      const vintage = searchParams.get('vintage')
      if (!vintage) return route.fulfill({ json: { latest: vintages[2], vintages: vintages.map(vintage => ({ vintage })),
        discovered_count: 3, updated_at: '2025-03-10', failures: [] } })
      if (vintage !== vintages[2]) {
        hold(vintage, route)
        return
      }
      return route.fulfill({ json: release(vintage) })
    }
    return route.fulfill({ status: 503, json: { error: 'Fixture API unavailable' } })
  })

  function release(vintage) {
    return { vintage, released: `${vintage}-10`, publication: {}, series: { balance: { label: 'Balance', unit: 'mb/d', table: 'Balance' } },
      curves: { balance: [{ period: vintage, value: 1, status: 'estimate_forecast' }] },
      table_notes: {}, errors: [], spreads: [], limitations: [], coverage_notes: [`Fixture release ${vintage}`] }
  }

  await page.goto(`${origin}/supply-demand`)
  await page.getByText('Computing global supply and demand…').waitFor()
  await waitForRoute(null)
  const cutoff = page.waitForRequest(request => request.url().includes('as_of=2025-02-01'))
  const canceled = page.waitForEvent('requestfailed', request => request.url().endsWith('/api/supply-demand/overview'))
  await page.locator('input[type=date]').fill('2025-02-01')
  await cutoff
  await canceled
  const cutoffRoute = await waitForRoute('2025-02-01')
  await cutoffRoute.fulfill({ status: 503, json: { error: 'Cutoff fixture unavailable' } })
  await page.getByText('Cutoff fixture unavailable').waitFor()

  await page.goto(`${origin}/market-structure`)
  await page.getByText('Two-month fixture result').waitFor()
  await page.getByRole('combobox').filter({ has: page.getByRole('option', { name: 'CL1–CL6' }) }).selectOption('cl1_cl6')
  await page.getByText('Loading spread history…').waitFor()
  assert.equal(await page.getByText('Two-month fixture result').count(), 0)
  const spreadRoute = await waitForRoute('cl1_cl6')
  await spreadRoute.fulfill({ status: 503, json: { error: 'Six-month fixture unavailable' } })
  await page.getByText('Six-month fixture unavailable').waitFor()

  await page.goto(`${origin}/eia/global-balance`)
  await page.getByText('Fixture release 2025-03').waitFor()
  const selector = page.getByRole('combobox', { name: 'STEO release' })
  await selector.selectOption('2025-01')
  await page.getByText('Loading STEO release…', { exact: true }).waitFor()
  await waitForRoute('2025-01')
  assert.equal(await page.getByText('Fixture release 2025-03').count(), 0)
  const abandoned = page.waitForEvent('requestfailed', request => request.url().includes('vintage=2025-01'))
  const second = page.waitForRequest(request => request.url().includes('vintage=2025-02'))
  await selector.selectOption('2025-02')
  await abandoned
  await second
  const olderRoute = await waitForRoute('2025-02')
  await olderRoute.fulfill({ json: release('2025-02') })
  await page.getByText('Fixture release 2025-02').waitFor()
  assert.equal(await selector.inputValue(), '2025-02')
  assert.deepEqual(exceptions, [])
})

test('equity history refresh keeps one underlying volatility panel', async t => {
  const base = process.env.SR_WEB_BASE || '/'
  const server = await preview({
    configFile: false, base, preview: { host: '127.0.0.1', port: 0 },
  })
  t.after(() => server.close())
  const browser = await chromium.launch()
  t.after(() => browser.close())
  const origin = `http://127.0.0.1:${server.httpServer.address().port}`
  const page = await fixturePage(browser, origin)
  const instrument = {
    id: 'us-test', symbol: 'TEST', name: 'Test instrument', kind: 'stock', venue: 'XNYS',
    currency: 'USD', timezone: 'America/New_York', references: { ibkr: { value: '1' } },
  }
  const overview = {
    instrument, series: [], selected: null, bars: [], gaps: [], jobs: [], stream: null, quote: null,
    collection: { enabled: false, intervals: [], priority: 1, stream_quotes: false, stream_minutes: false },
  }
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/equities/instrument')) return route.fulfill({ json: { ...overview, price_status: 'needs refresh' } })
    if (path.endsWith('/equities/instrument/refresh')) return route.fulfill({ json: { ...overview, price_status: 'unavailable' } })
    if (path.endsWith('/equities/volatility')) return route.fulfill({
      json: { instruments: [{ ...instrument, volatility: null }], history: {}, expected: '2026-12-18' },
    })
    return route.fulfill({ status: 404, json: { error: 'No fixture for this request' } })
  })
  await page.goto(`${origin}${base}equities/instruments/${instrument.id}`)
  await page.getByText('The requested bars are unavailable from current providers.').waitFor()
  const volatility = page.getByRole('region', { name: 'Underlying volatility', exact: true })
  await page.getByText(/0 IV observations/).waitFor()
  assert.equal(await volatility.count(), 1)
  assert.equal(await page.getByRole('heading', { name: 'Collection', exact: true }).count(), 1)
})
