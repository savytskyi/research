import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { chromium } from 'playwright'
import { preview } from 'vite'
import { fixturePage } from './fixturePage.mjs'

async function recordCanvas(page) {
  await page.addInitScript(() => {
    const contexts = new WeakMap()
    const paths = new WeakMap()
    window.chartOperations = canvas => contexts.get(canvas) ?? {}
    const methods = CanvasRenderingContext2D.prototype
    for (const method of ['clearRect', 'fillRect', 'beginPath', 'moveTo', 'lineTo', 'bezierCurveTo', 'stroke']) {
      const original = methods[method]
      methods[method] = function (...args) {
        const operations = contexts.get(this.canvas) ?? {}
        if (method === 'clearRect') contexts.set(this.canvas, {})
        else if (method === 'beginPath') paths.set(this, { starts: 0, segments: 0 })
        else if (method === 'stroke') operations[`stroke:${this.strokeStyle}`] = paths.get(this)
        else if (method === 'fillRect' && args[2] > 0 && args[3] > 0) {
          const key = `fillRect:${this.fillStyle}`
          operations[key] = (operations[key] ?? 0) + 1
        } else {
          const path = paths.get(this)
          if (path) path[method === 'moveTo' ? 'starts' : 'segments']++
        }
        if (method !== 'clearRect') contexts.set(this.canvas, operations)
        return original.apply(this, args)
      }
    }
  })
}

async function canvasOperations(chart) {
  const canvas = chart.locator('canvas').first()
  await canvas.waitFor()
  await canvas.evaluate(el => new Promise(resolve => {
    requestAnimationFrame(() => requestAnimationFrame(resolve))
  }))
  return canvas.evaluate(el => window.chartOperations(el))
}

const base = process.env.SR_WEB_BASE || '/'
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

const report = (date, overrides = {}) => ({
  date, managedLong: 100, managedShort: 60, managedNet: 40,
  producerLong: 220, producerShort: 200, producerNet: 20,
  ...overrides,
})
const initial = report('2026-11-03')
const latest = report('2026-11-10', {
  managedLong: 110, managedNet: 50, producerShort: 210, producerNet: 10,
})
const unavailable = 'Weekly change in managed-money net is unavailable.'
const commercialUnavailable = 'Weekly change in reported commercial shorts is unavailable.'
const cases = [
  {
    name: 'missing week',
    points: [initial, { ...latest, date: '2026-11-17', managedNetChange: 10 }],
    wow: ['No data', 'No data', 'No data'],
    commercial: commercialUnavailable,
  },
  {
    name: 'missing legs in the adjacent report',
    points: [
      initial,
      report('2026-11-10', { managedLong: null, managedNet: null, producerShort: null, producerNet: null }),
      { ...latest, date: '2026-11-17' },
    ],
    wow: ['No data', '0 contracts', 'No data'],
    commercial: commercialUnavailable,
  },
  {
    name: 'single observation',
    points: [latest],
    wow: ['No data', 'No data', 'No data'],
    commercial: commercialUnavailable,
  },
  {
    name: 'explicitly unavailable published net change',
    points: [initial, { ...latest, managedNetChange: null }],
    wow: ['+10 contracts', '0 contracts', 'No data'],
    commercial: 'Reported commercial shorts increased',
  },
  {
    name: 'flat changes and zero net',
    points: ['2026-11-03', '2026-11-10'].map(date =>
      report(date, { managedShort: 100, managedNet: 0, producerLong: 200, producerNet: 0, managedNetChange: 0 })),
    wow: ['0 contracts', '0 contracts', '0 contracts'],
    flow: 'Unchanged',
    managed: 'Flat (longs equal shorts). Weekly change',
    commercial: 'Flat (longs equal shorts). Reported commercial shorts were unchanged',
  },
  {
    name: 'holiday-shifted report with an omitted change column',
    points: [initial, { ...latest, date: '2026-11-13' }],
    wow: ['+10 contracts', '0 contracts', '+10 contracts'],
    flow: 'Longs added',
    managed: '(longs added)',
    commercial: 'Reported commercial shorts increased',
    bars: 1,
  },
  {
    name: 'missing latest commercial position',
    points: [initial, { ...latest, producerShort: null, producerNet: null, managedNetChange: 11 }],
    wow: ['+10 contracts', '0 contracts', '+11 contracts'],
    flow: 'Longs added',
    managed: '(longs added)',
    commercial: `Net position unavailable. ${commercialUnavailable}`,
    bars: 1,
  },
]

for (const mode of ['futures', 'combined']) {
  for (const fixture of cases) {
    test(`COT ${mode} presentation handles ${fixture.name}`, async t => {
      const page = await fixturePage(browser, url)
      t.after(() => page.close())
      await recordCanvas(page)
      const combined = mode === 'combined'
      const id = combined ? 'wti_fo' : 'wti'
      const query = combined ? '?report=combined' : ''
      await page.route('**/api/**', route => {
        const path = '/' + new URL(route.request().url()).pathname.slice(base.length)
        if (path === `/api/cot/${id}`) return route.fulfill({
          json: {
            meta: { id, name: 'Fixture WTI', source: 'CFTC', frequency: 'weekly', unit: 'contracts' },
            points: fixture.points,
          },
        })
        if (path === '/api/cot/catalog') return route.fulfill({ json: { instruments: [] } })
        return route.fulfill({ status: 503, json: {} })
      })

      await page.goto(`${url}${base}cot/wti/managed-money${query}`)
      const badge = `Weekly change: ${fixture.flow ?? 'No comparable week'}`
      await page.getByText(badge, { exact: true }).waitFor()
      assert.deepEqual(await page.locator('dd').filter({ hasText: /^WoW / }).allTextContents(),
        fixture.wow.map(change => `WoW ${change}`))
      await page.getByText('What does this mean?', { exact: true }).click()
      await page.locator('details p').filter({ hasText: fixture.managed ?? unavailable }).waitFor()

      await page.getByRole('button', { name: 'Weekly net change', exact: true }).click()
      const chart = page.getByLabel('Time-series chart: Weekly change in managed net', { exact: true })
      const operations = await canvasOperations(chart)
      assert.equal(operations['fillRect:#f5b942'] ?? 0, fixture.bars ?? 0)
      if (fixture.wow[0] === '0 contracts') {
        const plot = chart.getByRole('group', { name: /^Weekly change in managed net\./ })
        await plot.focus()
        await plot.press('End')
        await chart.locator('.chart-tooltip').getByText(combined ? '0 futures-equivalent contracts' : '0 contracts', { exact: true }).waitFor()
      }

      await page.goto(`${url}${base}cot/wti/producers${query}`)
      await page.getByText(badge, { exact: true }).waitFor()
      await page.getByText('What does this mean?', { exact: true }).click()
      await page.locator('details p').filter({ hasText: fixture.commercial }).waitFor()
    })
  }
}

const priceReports = ['2025-01-14', '2025-01-20', '2025-01-28', '2025-02-04', '2025-02-11']
const priceCases = [
  {
    name: 'one quote across five reports',
    quotes: [{ date: priceReports[0], value: 65 }],
    observation: /comparison unavailable.*endpoint is missing/,
    segments: 0,
  },
  {
    name: 'equal fresh endpoints with a gap between them',
    quotes: ['2025-01-14', '2025-01-17', '2025-02-04', '2025-02-11'].map(date => ({ date, value: 65 })),
    observation: /were both flat/,
    segments: 2,
  },
]

for (const market of ['wti', 'brent']) {
  for (const combined of [false, true]) {
    for (const fixture of priceCases) {
      test(`COT ${market} ${combined ? 'combined' : 'futures'} price overlay handles ${fixture.name}`, async t => {
        const page = await fixturePage(browser, url)
        t.after(() => page.close())
        await recordCanvas(page)
        const id = combined ? `${market}_fo` : market
        const title = market.toUpperCase()
        await page.route('**/api/**', route => {
          const path = '/' + new URL(route.request().url()).pathname.slice(base.length)
          if (path === `/api/cot/${id}`) return route.fulfill({
            json: {
              meta: { id, name: `Fixture ${title}`, source: market === 'wti' ? 'CFTC' : 'ICE', frequency: 'weekly', unit: 'contracts' },
              points: priceReports.map(date => report(date)),
            },
          })
          if (path === `/api/fred/${market}_daily`) return route.fulfill({ json: { points: fixture.quotes } })
          if (path === '/api/cot/catalog') return route.fulfill({ json: { instruments: [] } })
          return route.fulfill({ status: 503, json: {} })
        })

        const view = combined ? 'long-vs-short?report=combined' : 'managed-money'
        const spotResponse = page.waitForResponse(response => response.url().endsWith(`/api/fred/${market}_daily`))
        await page.goto(`${url}${base}cot/${market}/${view}`)
        assert.equal((await spotResponse).status(), 200)
        await page.getByRole('checkbox', { name: 'Price overlay' }).check()
        await page.getByText('Automated observation:', { exact: true }).locator('..').filter({ hasText: fixture.observation }).waitFor()
        const chart = page.getByLabel(new RegExp(`Time-series chart: .*, ${title} spot price`))
        const operations = await canvasOperations(chart)
        const path = operations['stroke:#37d39a']
        assert.equal(path?.segments ?? 0, fixture.segments)
        if (fixture.segments) assert.equal(path.starts, fixture.segments)
      })
    }
  }
}

test('CFTC native and weekly modes show distinct comparisons', async t => {
  const page = await fixturePage(browser, url)
  t.after(() => page.close())
  await page.route('**/api/**', route => {
    const path = new URL(route.request().url()).pathname
    if (path.endsWith('/api/cot/wti')) return route.fulfill({ json: {
      meta: { id: 'wti', name: 'Fixture WTI', source: 'CFTC', frequency: 'weekly', unit: 'contracts' },
      points: [report('2026-12-08'), report('2026-12-14', { managedLong: 108, managedNet: 48 }),
        report('2026-12-16', { managedLong: 110, managedNet: 50, managedNetChange: 10 })],
    } })
    if (path.endsWith('/api/cot/wti_fo')) return route.fulfill({ json: {
      meta: { id: 'wti_fo', name: 'Fixture WTI', source: 'CFTC', frequency: 'weekly', unit: 'contracts' },
      points: [report('2026-12-01'), report('2026-12-08')],
    } })
    if (path.endsWith('/api/cot/catalog')) return route.fulfill({ json: { instruments: [] } })
    return route.fulfill({ status: 503, json: {} })
  })
  await page.goto(`${url}${base}cot/wti/managed-money`)
  await page.getByText('Since previous report +2 contracts', { exact: true }).first().waitFor()
  await page.getByRole('button', { name: 'Weekly', exact: true }).click()
  await page.getByText('WoW +10 contracts', { exact: true }).first().waitFor()
  await page.getByRole('button', { name: 'All Reports', exact: true }).click()
  await page.getByText('Since previous report +2 contracts', { exact: true }).first().waitFor()
  await page.getByText('These are reported futures contracts from the futures-only report', { exact: false }).waitFor()
  await page.getByRole('button', { name: 'Futures + Options', exact: true }).click()
  await page.getByText('These are futures-equivalent contracts from the futures-and-options combined report', { exact: false }).waitFor()
  assert.equal(await page.getByText('reported futures contracts', { exact: false }).count(), 0)
})
