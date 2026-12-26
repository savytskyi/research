import assert from 'node:assert/strict'
import { mkdir } from 'node:fs/promises'
import { join } from 'node:path'
import { gzipSync } from 'node:zlib'
import { after, before, test } from 'node:test'
import { chromium } from 'playwright'
import { preview } from 'vite'
import { fixturePage } from './fixturePage.mjs'

const base = process.env.SR_WEB_BASE || '/'
const fixtureEnd = Date.parse('2026-12-09T17:00:00Z')
const fixtureStart = fixtureEnd - 3600000
const ns = ms => String(BigInt(Math.round(ms)) * 1000000n)
const dates = {
  earliest_date: '2026-09-01', latest_date: '2026-12-09', from_date: '2026-12-03', through: '2026-12-09',
  current_date: '2026-12-09', expires_at: '2026-12-18T14:30:00Z', expired: false, aliases: [],
  history: { recorded_dates: 70, complete_dates: 40, partial_dates: 30, quarantined_dates: 0, observed_ns: 3.6e15, usable_ns: 3.4e15, missing_ns: 3.6e14 },
}
const contracts = [
  { ...dates, id: 'CME:ESZ6', root: 'ES', symbol: 'ESZ6', exchange: 'CME', asset_class: 'equities' },
  { ...dates, id: 'CME:ESU6', root: 'ES', symbol: 'ESU6', exchange: 'CME', asset_class: 'equities',
    expired: true, latest_date: '2026-09-18', from_date: '2026-09-12', through: '2026-09-18' },
  { ...dates, id: 'NYMEX:CLF7', root: 'CL', symbol: 'CLF7', exchange: 'NYMEX', asset_class: 'commodities',
    current_date: '2026-12-20' },
]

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
  await server?.close()
})

function viewport(params, crypto) {
  const start = params.has('start') ? Date.parse(params.get('start')) : fixtureStart
  const stop = params.has('end') ? Date.parse(params.get('end')) : fixtureEnd
  const step = Math.max(5, Math.ceil((stop - start) / 180000))
  const columns = Math.ceil((stop - start) / (step * 1000))
  const rows = 90
  const values = new Float32Array(2 * columns * rows)
  const low = Number(params.get('lowPrice') ?? 90)
  const high = Number(params.get('highPrice') ?? 110)
  const priceStep = (high - low) / (rows - 1)
  const last = []
  const quotes = []
  const trade_points = []
  for (let c = 0; c < columns; c++) {
    if (c / columns > .41 && c / columns < .48) { last.push(null); continue }
    const mid = 42 + Math.round(9 * Math.sin(c / 43) + 4 * Math.cos(c / 8))
    for (let r = 0; r < rows; r++) {
      const largeLevel = (r === 26 && c > columns / 4) || (r === 69 && c < columns * .75)
      const size = largeLevel ? 26 + 7 * Math.sin(c / 4) : Math.max(0, 9 - Math.abs(r - mid) / 2) * ((c + r * 31) % 17) / 14
      if (size > 0) values[(r > mid ? 0 : columns * rows) + r * columns + c] = size
    }
    const price = high - mid * priceStep
    last.push([c * step, price])
    quotes.push([c * step, price - priceStep, price + priceStep])
    if (c % 6 === 0) trade_points.push([c * step, price, c % 5 === 0 ? 2 : c / 6 % 2, 1 + c % 19])
  }
  const intervals = [[ns(start), ns(start + .41 * (stop - start))], [ns(start + .48 * (stop - start)), ns(stop)]]
  return {
    start_ns: ns(start), end_ns: ns(start + columns * step * 1000),
    range_start_ns: ns(fixtureStart - 7 * 86400000), range_end_ns: ns(fixtureEnd + 86400000),
    bin_seconds: step, columns, rows, low_price: low, price_step: priceStep,
    progress: { ready: 1, preparing: 0, unavailable: 0 }, coverage: { ready: intervals, preparing: [], unavailable: [] },
    channels: crypto ? ['bid', 'ask'] : ['verified', 'partial'],
    quantities: gzipSync(Buffer.from(values.buffer)).toString('base64'),
    depth: intervals, market: intervals, trade_points, last, quotes,
    quantity_unit: crypto ? 'BTC' : 'contracts', price_unit: 'USD',
    profile: { timestamp_ms: stop - 1000, bids: [{ price: 99, quantity: 3 }], asks: [{ price: 101, quantity: 4 }] },
  }
}

async function setup(beforeViewport = async () => {}, beforeFlow = async () => {}, catalogStatus = () => 200) {
  const page = await fixturePage(browser, url, { viewport: { width: 1440, height: 1100 } })
  page.setDefaultTimeout(10_000)
  const requests = []
  const errors = []
  page.on('pageerror', error => errors.push(error.message))
  await page.route('**/api/**', async route => {
    const { pathname, searchParams } = new URL(route.request().url())
    const point = pathname.split('/').at(-1)
    if (point === 'crypto-viewport' || point === 'heatmap') {
      requests.push(searchParams)
      const override = await beforeViewport(searchParams)
      if (override?.error) return route.fulfill({ status: 429, json: override })
      const data = viewport(searchParams, point === 'crypto-viewport')
      return route.fulfill({ json: { ...data, ...override } })
    }
    if (pathname.endsWith('/crypto/catalog')) return route.fulfill({ status: catalogStatus(), json: { listings: [
      { id: 'binance:spot:BTCUSDT', exchange: 'binance', symbol: 'BTCUSDT', market: 'spot', volumeUnit: 'BTC', base: 'BTC', quote: 'USDT' },
      { id: 'binance:spot:ETHUSDT', exchange: 'binance', symbol: 'ETHUSDT', market: 'spot', volumeUnit: 'ETH', base: 'ETH', quote: 'USDT' },
    ], selection: {} } })
    if (point === 'flow-live') {
      const t = Date.now()
      return route.fulfill({ json: { book: { time_ms: t, bids: [[99, 5]], asks: [[101, 3]] },
        trades: [{ time_us: t * 1000, price: 100, quantity: 2, side: 'buy' }] } })
    }
    if (point === 'catalog' && pathname.includes('market-depth')) return route.fulfill({ json: {
      source: { id: 'depth_archive', label: 'Depth Archive' },
      sources: [{ id: 'depth_archive', label: 'Depth Archive' }], contracts,
      automatic: { 'CME:ES': 'CME:ESZ6', 'NYMEX:CL': 'NYMEX:CLF7' },
    } })
    if (point === 'crypto-selection') return route.fulfill({ json: {
      from_date: '2026-12-03', through: '2026-12-09', start_ms: Date.parse('2026-12-03'), end_ms: fixtureEnd,
      historical: true, days: [{ session_date: '2026-12-09', session_status: 'partial',
        coverage_pct: 12.5, first_recorded_ns: ns(fixtureStart), last_recorded_ns: ns(fixtureEnd) }],
    } })
    if (point === 'crypto-calendar') {
      const session_date = searchParams.get('month') + '-01'
      const start_ms = Date.parse(session_date + 'T00:00:00Z')
      return route.fulfill({ json: { days: [{
        session_date, start_ms, end_ms: start_ms + 86_400_000, session_status: 'partial',
        first_recorded_ns: ns(start_ms), last_recorded_ns: ns(start_ms + 60_000),
        coverage_pct: .1, ready_book_hours: 1, ready_trade_blocks: 0,
        feeds: { books: { first: start_ms, last: start_ms + 60_000, minutes: [[0, 2]], resets: 0 } },
      }] } })
    }
    if (point === 'calendar') return route.fulfill({ json: { days: [
      { session_date: '2026-12-09', session_status: 'complete', coverage_pct: 100, first_recorded_ns: ns(fixtureStart) },
    ] } })
    if (point === 'best-quotes') return route.fulfill({ json: { captures: [], rows: [], status: 'unavailable' } })
    return route.fulfill({ status: 503, json: {} })
  })
  return { page, requests, errors }
}

async function screenshot(chart, name) {
  const folder = process.env.SR_DEPTH_SCREENSHOTS
  if (folder) {
    await mkdir(folder, { recursive: true })
    await chart.screenshot({ path: join(folder, name + '.png') })
  }
}

test('Crypto pans, zooms, inspects gaps and returns to a live book', async () => {
  const { page, requests, errors } = await setup()
  try {
    await page.goto(`${url}${base}crypto/market-depth?window=1h`)
    const chart = page.getByRole('region', { name: 'Market Depth', exact: true })
    const canvas = chart.getByRole('img', { name: 'Market Depth in UTC' })
    await canvas.waitFor()
    await chart.getByRole('heading', { name: 'Current order book' }).waitFor()
    const colors = await canvas.evaluate(node => {
      const pixels = node.getContext('2d').getImageData(0, 0, node.width, node.height).data
      let buy = false
      let sell = false
      for (let i = 0; i < pixels.length; i += 4) {
        const [r, g, b] = [pixels[i], pixels[i + 1], pixels[i + 2]]
        buy ||= g > 125 && g > r * 2 && g > b * 1.15
        sell ||= r > 165 && r > g * 1.55 && r > b * 1.5 && g < 125
      }
      return { buy, sell }
    })
    assert.deepEqual(colors, { buy: true, sell: true })
    await chart.getByRole('button', { name: 'Pause live' }).click()
    await chart.getByRole('button', { name: 'Follow Latest' }).waitFor()
    await chart.getByLabel('Liquidity scale').selectOption('linear')
    await Promise.all([
      page.waitForRequest(request => new URL(request.url()).searchParams.has('lowPrice')),
      chart.getByRole('button', { name: 'Price +' }).click(),
    ])
    await chart.getByRole('button', { name: 'Fit prices' }).click()
    const before = requests.length
    const box = await canvas.boundingBox()
    await page.mouse.move(box.x + box.width * .4, box.y + box.height * .45)
    await page.mouse.wheel(0, -180)
    await page.waitForFunction(count => performance.getEntriesByType('resource').filter(entry =>
      entry.name.includes('crypto-viewport')).length > count, before)
    await chart.getByRole('button', { name: 'Reset View' }).click()
    await chart.getByRole('button', { name: 'Follow Latest' }).click()
    await chart.getByRole('heading', { name: 'Current order book' }).waitFor()
    await screenshot(chart, 'crypto-btcusdt-live-fixture')
    await chart.getByRole('button', { name: 'Coverage', exact: true }).click()
    const activeDay = chart.getByRole('region', { name: 'Coverage calendar' }).getByRole('button', { name: /-01, partial/ })
    await activeDay.click()
    await chart.getByRole('button', { name: 'Snapshots at 00:00 UTC' }).click()
    await chart.getByRole('button', { name: 'Follow Latest' }).waitFor()
    await chart.getByText('1 prepared book hours · 0 prepared 15-minute trade blocks').waitFor()
    assert.deepEqual(errors, [])
  } finally { await page.close() }
})

test('wheel previews before the response and a repeated listing uses the decoded cache', async () => {
  const { promise: gate, resolve: finish } = Promise.withResolvers()
  let delayed = false
  const { page, requests, errors } = await setup(params => {
    if (delayed && params.get('instrument') === 'binance:spot:BTCUSDT') return gate
  })
  try {
    await page.goto(`${url}${base}crypto/market-depth?end=${new Date(fixtureEnd).toISOString()}`)
    const chart = page.getByRole('region', { name: 'Market Depth', exact: true })
    const canvas = chart.getByRole('img', { name: 'Market Depth in UTC' })
    await canvas.waitFor()
    const before = await canvas.evaluate(node => node.toDataURL())
    const box = await canvas.boundingBox()
    delayed = true
    await page.mouse.move(box.x + box.width * .4, box.y + box.height * .45)
    const request = page.waitForRequest(next => next.url().includes('crypto-viewport'))
    await page.mouse.wheel(0, -180)
    await chart.getByText('Preview · Updating view', { exact: false }).waitFor()
    assert.notEqual(await canvas.evaluate(node => node.toDataURL()), before)
    await request
    finish()
    delayed = false
    await chart.getByText('Preview · Updating view', { exact: false }).waitFor({ state: 'hidden' })
    await page.getByLabel('Venue and listing').selectOption('binance:spot:ETHUSDT')
    await chart.getByRole('heading', { name: 'Latest book in view' }).waitFor()
    const count = requests.length
    await page.getByLabel('Venue and listing').selectOption('binance:spot:BTCUSDT')
    await chart.getByRole('heading', { name: 'Latest book in view' }).waitFor()
    assert.equal(requests.length, count)
    assert.deepEqual(errors, [])
  } finally {
    finish()
    await page.close()
  }
})

test('contracts open on all history, and CL stays selected across the archive and reloads', async () => {
  const { page, requests, errors } = await setup()
  const instrument = page.getByRole('combobox', { name: 'Instrument', exact: true })
  const contract = page.getByLabel('Contract', { exact: true })
  const home = `${url}${base}market-depth/sessions`
  try {
    await page.goto(`${home}/viewer`)
    await page.getByRole('option', { name: 'Automatic · ESZ6' }).waitFor({ state: 'attached' })
    assert.equal(await instrument.inputValue(), 'CME:ES')
    assert.equal(await contract.inputValue(), '')
    await page.getByRole('region', { name: 'Market Depth', exact: true }).getByRole('img').waitFor()
    assert.ok(requests.some(p => p.get('contract') === 'CME:ESZ6' && !p.has('from') && !p.has('through')))
    assert.equal(await page.getByRole('button', { name: 'All history' }).getAttribute('aria-pressed'), 'true')
    await page.getByLabel('Available history').getByText('70 dates recorded', { exact: false }).waitFor()
    await contract.selectOption('CME:ESU6')
    await page.getByText('Historical data', { exact: false }).first().waitFor()
    await instrument.selectOption('NYMEX:CL')
    await page.getByRole('option', { name: 'Automatic · CLF7' }).waitFor({ state: 'attached' })
    await page.getByText(/Historical data.*2026-09-01 to 2026-12-09/).waitFor()
    await page.getByRole('button', { name: 'Latest week' }).click()
    await page.getByText(/Historical data.*2026-12-03 to 2026-12-09/).waitFor()
    await page.getByLabel('From trading date').fill('2026-12-06')
    await page.getByRole('button', { name: 'Apply dates' }).click()
    for (const suffix of ['commodities/market-depth', 'market-depth/sessions/viewer']) {
      await page.goto(`${url}${base}${suffix}`)
      await page.getByRole('option', { name: 'Automatic · CLF7' }).waitFor({ state: 'attached' })
      assert.equal(await instrument.inputValue(), 'NYMEX:CL', suffix)
      assert.equal(await page.getByLabel('From trading date').inputValue(), '2026-12-06', suffix)
    }
    await page.goto(`${url}${base}market-depth`)
    await page.getByRole('option', { name: 'Automatic · CLF7' }).waitFor({ state: 'attached' })
    assert.equal(await instrument.inputValue(), 'NYMEX:CL')
    await page.reload()
    await page.getByRole('option', { name: 'Automatic · CLF7' }).waitFor({ state: 'attached' })
    assert.equal(await instrument.inputValue(), 'NYMEX:CL')
    assert.deepEqual(errors, [])
  } finally { await page.close() }
})

test('crypto defaults to the latest retained UTC week and preserves its listing', async () => {
  const { page, requests } = await setup()
  try {
    await page.goto(`${url}${base}crypto/market-depth`)
    const coverage = page.locator('summary').filter({ hasText: 'Historical data' })
    await coverage.waitFor().catch(async error => {
      throw new Error(`${error.message}
${await page.locator('main').innerText()}`)
    })
    assert.match(await coverage.innerText(), /1 partial.*6 missing/)
    await page.getByRole('img', { name: 'Market Depth in UTC' }).waitFor()
    assert.ok(requests.some(p => p.get('start')?.startsWith('2026-12-03T') && p.get('end')?.startsWith('2026-12-09T')))
    await page.getByLabel('Venue and listing').selectOption('binance:spot:ETHUSDT')
    await page.reload()
    await page.getByRole('option', { name: /ETHUSDT/ }).waitFor({ state: 'attached' })
    assert.equal(await page.getByLabel('Venue and listing').inputValue(), 'binance:spot:ETHUSDT')
  } finally { await page.close() }
})

test('manual time and price axes survive pending raster refreshes, failed catalog polling and fullscreen', async () => {
  let failCatalog = false
  let manualReads = 0
  const { page, requests, errors } = await setup(params => {
    if (!params.has('lowPrice')) return
    const reads = ++manualReads
    return {
      progress: { ready: 1, preparing: 1, unavailable: 0 },
      low_price: Number(params.get('lowPrice')) - reads,
      end_ns: ns(Date.parse(params.get('end')) + 1000 * reads),
    }
  }, undefined, () => failCatalog ? 503 : 200)
  try {
    await page.addInitScript(() => {
      const border = CanvasRenderingContext2D.prototype.strokeRect
      const label = CanvasRenderingContext2D.prototype.fillText
      CanvasRenderingContext2D.prototype.strokeRect = function (...args) {
        if (this.canvas.matches('canvas[aria-label^="Market Depth in "]')) this.canvas.axisLabels = []
        return border.apply(this, args)
      }
      CanvasRenderingContext2D.prototype.fillText = function (text, ...args) {
        this.canvas.axisLabels?.push(text)
        return label.call(this, text, ...args)
      }
    })
    await page.clock.install({ time: new Date('2026-12-20T14:00:00Z') })
    await page.goto(`${url}${base}crypto/market-depth?end=${new Date(fixtureEnd).toISOString()}`)
    const chart = page.getByRole('region', { name: 'Market Depth', exact: true })
    const canvas = chart.getByRole('img', { name: 'Market Depth in UTC' })
    await canvas.scrollIntoViewIfNeeded()
    const box = await canvas.boundingBox()
    const drag = async (x, y, dx, dy) => {
      await page.mouse.move(box.x + x, box.y + y)
      await page.mouse.down()
      await page.mouse.move(box.x + x + dx, box.y + y + dy, { steps: 4 })
      await page.mouse.up()
    }
    await Promise.all([
      page.waitForRequest(request => new URL(request.url()).searchParams.has('lowPrice')),
      drag(box.width - 30, box.height / 2, 0, -55),
    ])
    await Promise.all([
      page.waitForRequest(request => {
        const params = new URL(request.url()).searchParams
        return params.has('lowPrice') && params.get('start') !== new Date(fixtureStart).toISOString()
      }),
      drag(box.width * .5, box.height - 14, -120, 0),
    ])
    await chart.getByText('Preview · Updating view', { exact: false }).waitFor({ state: 'hidden' })
    const selected = requests.at(-1).toString()
    const labels = () => canvas.evaluate(node => node.axisLabels)
    const before = await labels()
    assert.ok(before.filter(label => /\d:\d\d/.test(label)).length > 2)
    failCatalog = true
    for (let i = 0; i < 2; i++) {
      const refreshed = page.waitForResponse(response => response.url().includes('crypto-viewport?' + selected))
      await page.clock.fastForward(16_000)
      await refreshed
      await chart.getByText('1 hour of depth preparing', { exact: false }).waitFor()
      assert.deepEqual(await labels(), before)
    }
    await page.getByText('Listing refresh failed.', { exact: false }).waitFor()
    await chart.getByRole('button', { name: 'Fullscreen', exact: true }).click()
    await chart.getByRole('button', { name: 'Exit fullscreen' }).click()
    assert.equal(requests.at(-1).toString(), selected)
    await chart.getByLabel('Price overlay').selectOption('midpoint')
    await chart.getByText('More chart settings', { exact: true }).click()
    await chart.getByLabel('Time zone').selectOption('America/Chicago')
    await chart.getByRole('img', { name: 'Market Depth in America/Chicago' }).waitFor()
    failCatalog = false
    await page.reload()
    await chart.getByRole('img', { name: 'Market Depth in America/Chicago' }).waitFor()
    assert.equal(await chart.getByLabel('Price overlay').inputValue(), 'midpoint')
    assert.deepEqual(errors, [])
  } finally { await page.close() }
})

test('averaged crypto depth fills in without moving manual axes and keeps the price overlay choice', async () => {
  let pending = true
  const { page, requests, errors } = await setup(async params => ({
    aggregation: params.get('method'),
    progress: { ready: 1, preparing: pending ? 3 : 0, unavailable: 0 },
    recorded_depth: { samples: 700, price: [12.3, 13.2], bps: [2.7, 2.9], max_bps: [4, 5] },
    column_reach: [[0, 95, 105]],
  }))
  await page.goto(`${url}${base}crypto/market-depth?window=6h&end=2026-12-09T17:00:00Z`)
  const chart = page.getByRole('img', { name: /Market Depth in/ })
  await chart.waitFor()
  await page.getByText(/3 hours of depth preparing/).waitFor()
  assert.equal(requests[0].get('method'), 'average')
  await page.getByText(/12\.3 USD \(2\.7 bps, 0\.027%\) below and 13\.2 USD/).waitFor()
  await page.getByRole('button', { name: 'Price +' }).click()
  await page.waitForFunction(() => document.body.innerText.includes('Fit prices'))
  const zoomed = () => requests.filter(params => params.has('lowPrice'))
  while (zoomed().length < 2) await page.waitForTimeout(100)
  pending = false
  await page.getByText(/hours of depth preparing/).waitFor({ state: 'detached' }).catch(() => {})
  await page.waitForFunction(() => !document.body.innerText.includes('hours of depth preparing'))
  const bounds = new Set(zoomed().map(params => [params.get('start'), params.get('end'), params.get('lowPrice'), params.get('highPrice')].join()))
  assert.equal(bounds.size, 1)
  const overlay = page.getByLabel('Price overlay')
  assert.equal(await overlay.inputValue(), 'last')
  await overlay.selectOption('midpoint')
  await page.reload()
  await chart.waitFor()
  assert.equal(await overlay.inputValue(), 'midpoint')
  assert.deepEqual(errors, [])
  await page.close()
})

test('a zoom refused while the server stops the previous view loads without a manual retry', async () => {
  let refusals = 2
  const { page, requests, errors } = await setup(async params => {
    if (params.has('lowPrice') && refusals-- > 0) return { error: 'Another Market Depth viewport is loading.' }
  })
  await page.goto(`${url}${base}crypto/market-depth?window=1h&end=2026-12-09T17:00:00Z`)
  await page.getByRole('img', { name: /Market Depth in/ }).waitFor()
  await page.getByRole('button', { name: 'Price +' }).click()
  await page.getByText(/Updating view/).waitFor()
  await page.getByText(/Updating view/).waitFor({ state: 'detached' })
  assert.equal(requests.filter(params => params.has('lowPrice')).length, 3)
  assert.equal(await page.getByRole('button', { name: 'Retry' }).count(), 0)
  assert.deepEqual(errors, [])
  await page.close()
})
