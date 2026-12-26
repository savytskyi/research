import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { chromium } from 'playwright'
import { preview } from 'vite'
import { fixturePage } from './fixturePage.mjs'

// Build the app and install Playwright's Chromium before running these tests.
const base = process.env.SR_WEB_BASE || '/'
const id = '11111111-1111-4111-8111-111111111111'
const at = ['2026-03-02T22:00:00Z', '2026-02-02T22:00:00Z']
let browser
let server
let url

before(async () => {
  server = await preview({ configFile: false, base, preview: { host: '127.0.0.1', port: 0 } })
  url = `http://127.0.0.1:${server.httpServer.address().port}`
  browser = await chromium.launch()
})

after(async () => {
  await browser?.close()
  if (server) await new Promise(resolve => server.httpServer.close(resolve))
})

const catalog = {
  version: 1, extensions: [],
  signals: [{ id: 'technical.macd_cross', kind: 'event', category: 'technical', description: 'MACD line crosses its signal line', timeframes: ['1h', '1d'], instruments: [],
    parameters: [{ name: 'direction', type: 'string', default: 'up', choices: ['up', 'down'], description: '', minimum: null, maximum: null }],
    output: { type: 'boolean', unit: '' }, availability: 'at the bar close', history: 'Stored bars', owner: 'core', version: 1 }],
  outcomes: [{ id: 'forward.return', description: 'Return', parameters: [], requires_target: false, unit: '%', directional: true }],
}
const instruments = ['CL', 'NG'].map(symbol => ({ id: `futures:${symbol}`, symbol, alias: symbol, name: symbol, asset_class: 'Commodity futures', timeframes: ['1h', '1d'] }))
const summary = (mean, positive) => ({ n: 40, independent: 40, mean, median: mean, std: 1, positive, negative: 100 - positive, ci95: [mean - 0.2, mean + 0.2],
  percentiles: Object.fromEntries(['5', '10', '25', '50', '75', '90', '95'].map(key => [key, mean])) })
const measuredRow = { horizon: 'sessions:1', status: 'ok', price_timeframe: '1d', occurrences: 40, signal: summary(0.1, 55), baseline: summary(0.2, 60),
  excess: { value: -0.1, ci95: [-0.3, 0.1], p: 0.3, p_holm: 0.6 }, excess_positive: { value: -5, ci95: [-9, -1], p: 0.4 }, matched: null, excursions: {}, distribution: null, missing: {},
  warnings: ['below_baseline_rate'] }

function result(config) {
  const prices = { '1d': { bars: 500, first: '2024-12-01T00:00:00Z', last: '2026-12-01T00:00:00Z' } }
  return {
    key: `${config.mode}-result`, cached: false, created_at: '2026-12-01T00:00:00Z', code_revision: null, config: { ...config, as_of: '2026-12-01T00:00:00Z' },
    config_sha256: 'a'.repeat(64), result_sha256: 'b'.repeat(64), methodology: {}, signal: { id: config.signal, description: 'MACD', availability: 'at the bar close', unit: '' },
    outcome: { id: 'forward.return', description: 'Return', unit: '%', directional: true, params: {} }, family: { tests: 1, methods: 'Holm' }, comparability: [], notes: [],
    analyses: config.instruments.flatMap(instrument => config.timeframes.map(timeframe => ({
      instrument, timeframe, status: 'ok', horizons: [measuredRow], event_study: null,
      coverage: { observations: 400, unknown: 0, unknown_reasons: {}, first: at[1], last: at[0], prices },
      occurrences: { total: 2, columns: { evaluated: at, value: [1, 1], reference_price: [70, 71], entry_price: [70.1, 71.1] },
        horizons: { 'sessions:1': { outcome: [0.5, null], reason: ['', 'unresolved'], favorable: [1, null], adverse: [1, null] } } },
    }))),
  }
}

for (const width of [390, 1280]) {
  test(`a matrix cell opens its detailed research at ${width}px`, async t => {
    const page = await fixturePage(browser, url, { viewport: { width, height: 900 } })
    t.after(() => page.close())
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    const requests = []
    const saved = []
    await page.route('**/api/**', route => {
      const request = route.request()
      const path = new URL(request.url()).pathname.slice(base.length - 1)
      const root = '/api/quantlab/signals'
      const body = request.method() === 'POST' ? request.postDataJSON() : null
      if (path === root) return route.fulfill({ json: catalog })
      if (path === `${root}/instruments`) return route.fulfill({ json: instruments })
      if (path === `${root}/research`) {
        requests.push(body)
        return route.fulfill({ status: 202, json: { id, status: 'queued' } })
      }
      if (path === `${root}/jobs/${id}`) return route.fulfill({ json: { id, status: 'complete', result: result(requests.at(-1)) } })
      if (path === `${root}/saved`) {
        saved.push(body)
        return route.fulfill({ status: 201, json: { id, ...body } })
      }
      if (path === `${root}/bars`) return route.fulfill({ json: { instrument: body.instrument, timeframe: '1d', provenance: { source: 'Fixture' },
        start: ['2026-03-01T23:00:00Z', '2026-03-02T23:00:00Z'], end: ['2026-03-02T22:00:00Z', '2026-03-03T22:00:00Z'],
        open: [70, 70.1], high: [71, 72], low: [69, 70], close: [70, 71], volume: [1, 1], contract: [null, null] } })
      return route.fulfill({ status: 503, json: {} })
    })
    await page.goto(`${url}${base}quantlab/signals?mode=matrix&signal=technical.macd_cross&instruments=futures:CL,futures:NG&timeframes=1h,1d&horizons=sessions:1&run=1`)
    const cells = page.getByRole('region', { name: 'Matrix cells' })
    await cells.waitFor()
    assert.deepEqual([requests[0].mode, requests[0].timeframes], ['matrix', ['1h', '1d']])
    const size = await page.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.clientWidth])
    assert.ok(size[0] <= size[1], `Document is ${size[0]}px at ${size[1]}px`)

    await cells.getByRole('row').nth(4).getByRole('button', { name: 'NG' }).click()
    await page.getByRole('region', { name: 'Results by forward horizon' }).waitFor()
    assert.deepEqual([requests[1].mode, requests[1].instruments, requests[1].timeframes], ['signal', ['futures:NG'], ['1d']])
    // 55% wins against a 60% baseline is not an edge.
    await page.getByText('Below baseline rate').waitFor()
    await page.getByRole('region', { name: 'Historical occurrences' }).getByRole('button').first().click()
    await page.getByRole('button', { name: 'Close chart' }).waitFor()

    const link = new URL(await page.getByRole('link', { name: 'Create strategy' }).getAttribute('href'), url)
    const strategy = JSON.parse(link.searchParams.get('strategy'))
    assert.deepEqual([strategy.instrument, strategy.timeframe, strategy.long.entry.all[0].signal], ['futures:NG', '1d', 'technical.macd_cross'])

    await page.getByRole('button', { name: 'Save', exact: true }).click()
    await page.getByRole('button', { name: 'Save configuration' }).click()
    await page.getByText('Saved.').waitFor()
    assert.equal(saved[0].provenance.result_sha256, 'b'.repeat(64))
    assert.equal('as_of' in saved[0].config, false)
    assert.deepEqual(errors, [])
  })
}
