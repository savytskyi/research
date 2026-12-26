import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { chromium } from 'playwright'
import { preview } from 'vite'
import { fixturePage } from './fixturePage.mjs'

// Build the app and install Playwright's Chromium before running these tests.
const base = process.env.SR_WEB_BASE || '/'
let browser
let server
let url

before(async () => {
  server = await preview({
    configFile: false,
    base,
    preview: { host: '127.0.0.1', port: 0 },
  })
  const address = server.httpServer.address()
  url = `http://127.0.0.1:${address.port}`
  browser = await chromium.launch()
})

after(async () => {
  await browser?.close()
  if (server) await new Promise(resolve => server.httpServer.close(resolve))
})

async function assertFits(page, width, controls) {
  const size = await page.evaluate(() => ({
    document: document.documentElement.scrollWidth,
    viewport: document.documentElement.clientWidth,
  }))
  assert.equal(size.viewport, width)
  assert(size.document <= size.viewport, `Document is ${size.document}px at ${size.viewport}px`)
  for (const control of controls) {
    const { x, width } = await control.boundingBox()
    assert(x >= 0 && x + width <= size.viewport, `Selector is outside ${size.viewport}px viewport`)
  }
}

for (const width of [320, 390]) {
  test(`QuantLab and Option Chains keep long selectors inside a ${width}px viewport`, async t => {
    const page = await fixturePage(browser, url, { viewport: { width, height: 900 }, isMobile: true })
    t.after(() => page.close())
    page.setDefaultTimeout(60_000)
    const name = 'International long-dated commodity options instrument with multiple listed exchange series'
    const series = 'Long exchange series label with settlement and multiplier details for the selected expiration'
    const responses = {
      '/api/options/research/chain-instruments': {
        instruments: [{ id: 'test', symbol: 'TEST', name, kind: 'equity', currency: 'USD', providers: ['ibkr'] }],
      },
      '/api/options/research/expirations': {
        status: 'ok', reference_price: 100, expirations: [{ date: '2027-01-15', series }],
      },
      '/api/options/research/chain': {
        status: 'ok', contracts: [{
          contract: { strike: '100', right: 'C', series, venue: 'CBOE', quote_currency: 'USD', multiplier: '100' },
          reference: { provider: 'ibkr', namespace: 'conid', value: '1' },
          quote: null,
        }],
      },
    }
    await page.route('**/*', route => {
      const request = new URL(route.request().url())
      const path = '/' + request.pathname.slice(base.length)
      if (path.startsWith('/api/')) {
        const json = responses[path]
        return json ? route.fulfill({ json }) : route.fulfill({ status: 503, json: {} })
      }
      return route.fallback()
    })

    await page.goto(`${url}${base}quantlab`, { waitUntil: 'domcontentloaded' })
    const indicator = page.locator('label').filter({ hasText: /^Indicator/ }).locator('select')
    await indicator.waitFor()
    const longest = await indicator.locator('option').evaluateAll(options =>
      options.reduce((a, b) => a.text.length >= b.text.length ? a : b).value)
    await indicator.selectOption(longest)
    await assertFits(page, width, [indicator])

    await page.goto(`${url}${base}options/chains`, { waitUntil: 'domcontentloaded' })
    const instrument = page.locator('label').filter({ hasText: /^Instrument/ }).locator('select')
    await instrument.selectOption('test')
    assert((await instrument.locator('option:checked').textContent()).includes(name))
    const expiration = page.locator('label').filter({ hasText: /^Expiration \/ series/ }).locator('select')
    await expiration.waitFor()
    assert((await expiration.locator('option:checked').textContent()).includes(series))
    await assertFits(page, width, [instrument, expiration])

    await page.getByRole('button', { name: /load chain/i }).click()
    const table = page.getByRole('region', { name: 'Options chain table' })
    await table.waitFor()
    assert(await table.evaluate(el => el.scrollWidth > el.clientWidth))
    await assertFits(page, width, [instrument, expiration])
  })
}

test('QuantLab loads saved studies on demand and opens a saved release study', async t => {
  const page = await fixturePage(browser, url)
  t.after(() => page.close())
  const study = {
    id: 'release-study',
    created_at: '2026-12-01T10:00:00Z',
    parameters: { study: 'events', market: 'CL', start: '2026-01-01', end: '2026-11-30' },
    result: {
      study: 'events',
      coverage: { first: '2026-01-01', last: '2026-11-30', observed: 200, expected: 200 },
      releases: 1,
      horizons: [{ horizon: 1, n: 1, mean: 0.5, median: 0.5, win: 100 }],
      rows: [{ date: '2026-11-25', basis: 'Publisher', values: { 1: 0.5 } }],
    },
  }
  let listRequests = 0
  await page.route('**/*', route => {
    const request = new URL(route.request().url())
    const path = '/' + request.pathname.slice(base.length)
    if (path === '/api/quantlab/saved') {
      if (request.searchParams.get('id') === study.id) return route.fulfill({ json: study })
      listRequests += 1
      return listRequests === 1
        ? route.fulfill({ status: 503, json: { error: 'Saved studies temporarily unavailable' } })
        : route.fulfill({ json: { runs: [study] } })
    }
    if (path.startsWith('/api/')) return route.fulfill({ status: 503, json: {} })
    return route.fallback()
  })

  await page.goto(`${url}${base}quantlab`, { waitUntil: 'domcontentloaded' })
  const summary = page.getByText('Saved studies', { exact: true })
  await summary.waitFor()
  assert.equal(listRequests, 0)
  await summary.click()
  await page.getByText('Saved studies temporarily unavailable', { exact: true }).waitFor()
  await summary.click()
  await page.getByText('Saved studies temporarily unavailable', { exact: true }).waitFor({ state: 'detached' })
  await summary.click()
  await page.getByRole('button', { name: 'Open study' }).click()
  await page.getByRole('heading', { name: 'Reactions by horizon' }).waitFor()
  await page.getByText('2026-11-25', { exact: true }).waitFor()
  assert.equal(listRequests, 2)
})

test('Commodity cutoff changes reload the requested date within the research view', async t => {
  const page = await fixturePage(browser, url)
  t.after(() => page.close())
  await page.route('**/*', route => {
    const request = new URL(route.request().url())
    const path = '/' + request.pathname.slice(base.length)
    return path.startsWith('/api/') ? route.fulfill({ status: 503, json: {} }) : route.fallback()
  })

  for (const [route, endpoint, query] of [
    ['inventories', 'inventory-intel', 'window=10'],
    ['supply-demand', 'supply-demand', 'country=US'],
  ]) {
    await page.goto(`${url}${base}${route}?${query}`, { waitUntil: 'domcontentloaded' })
    const date = page.getByLabel('As of')
    await date.waitFor()
    const originalUrl = page.url()
    const originalHistory = await page.evaluate(() => history.length)
    const request = page.waitForRequest(request => {
      const current = new URL(request.url())
      return current.pathname === `${base}api/${endpoint}/overview` && current.searchParams.get('as_of') === '2026-01-15'
    })
    await date.fill('2026-01-15')
    const params = new URL((await request).url()).searchParams
    if (endpoint === 'inventory-intel') {
      await page.waitForURL(current => current.searchParams.get('as_of') === '2026-01-15')
      assert.equal(new URL(page.url()).searchParams.get('window'), '10')
      assert.equal(params.get('window'), '10')
      assert.equal(params.get('provenance'), 'strict')
    } else {
      // Supply & Demand is embedded in a subject page, with its own router.
      assert.equal(page.url(), originalUrl)
    }
    assert.equal(await page.evaluate(() => history.length), originalHistory)
    await page.getByRole('button', { name: 'Latest', exact: true }).click()
    await page.getByRole('button', { name: 'Latest', exact: true }).waitFor({ state: 'detached' })
    assert.equal(await date.inputValue(), '')
  }
})
