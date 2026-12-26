import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { chromium } from 'playwright'
import { preview } from 'vite'
import { fixturePage } from './fixturePage.mjs'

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

test('row chart draws on canvas and keeps missing values out of the tooltip', async () => {
  const page = await fixturePage(browser, url, { viewport: { width: 1280, height: 900 } })
  try {
    await page.goto(`${url}${base}charts/gallery`)
    const chart = page.getByRole('group', { name: /^Score \/ Revision\./ })
    await chart.locator('canvas').first().waitFor()
    await chart.focus()
    await chart.press('Home')
    await chart.press('ArrowRight')
    await chart.press('ArrowRight')
    const tip = chart.locator('.chart-tooltip')
    await tip.getByText('Revision', { exact: true }).waitFor()
    await tip.getByText('Score', { exact: true }).waitFor({ state: 'hidden' })
    await chart.press('ArrowRight')
    await tip.getByText('Score', { exact: true }).waitFor()
    await page.setViewportSize({ width: 390, height: 820 })
    await chart.locator('canvas').first().waitFor()
    await page.waitForFunction(() => Array.from(document.querySelectorAll('canvas')).some(el =>
      el.parentElement?.ariaLabel?.startsWith('Score / Revision') && el.width > 0 && el.width <= 390
    ))
    await page.getByRole('button', { name: 'Reset history navigator' }).last().click()
    const canvas = await chart.locator('canvas').first().elementHandle()
    await page.getByRole('link', { name: '← Charts and builder', exact: true }).last().click()
    await chart.waitFor({ state: 'detached' })
    assert.equal(await chart.count(), 0)
    assert.equal(await canvas.evaluate(element => element.width), 0)
  } finally {
    await page.close()
  }
})

test('China crude balance plots the reported NBS refinery processing series', async t => {
  const page = await fixturePage(browser, url, { viewport: { width: 1280, height: 900 } })
  t.after(() => page.close())
  await page.addInitScript(() => {
    const points = new WeakMap()
    const methods = CanvasRenderingContext2D.prototype
    for (const method of ['beginPath', 'moveTo', 'lineTo', 'stroke']) {
      const original = methods[method]
      methods[method] = function (...args) {
        if (method === 'beginPath') points.set(this, [])
        else if (method === 'moveTo' || method === 'lineTo') points.get(this)?.push(args)
        else if (this.strokeStyle === '#2ea043') this.canvas.refineryLine = points.get(this)
        return original.apply(this, args)
      }
    }
  })
  const rows = [12, 14, 16].map((throughput, i) => {
    const period = `2026-0${i + 3}`
    return {
      period, kind: 'month', start: `${period}-01`, end: `${period}-28`, days: 28,
      throughput, imports: 9, production: 4, exports: 0.1, residual: null, residual_mb: null,
      refinery_intake: 17 - i, inputs: {}, missing: {},
    }
  })
  await page.route('**/api/**', route => {
    const pathname = new URL(route.request().url()).pathname
    if (pathname.endsWith('/market-pulse')) return route.fulfill({ json: { pulse: {} } })
    if (pathname.endsWith('/inventory-intel/china_balance')) {
      return route.fulfill({ json: { available: true, rows, gaps: [], conflicts: [], rejected: [] } })
    }
    return route.fulfill({ status: 503, json: {} })
  })
  await page.goto(`${url}${base}desk/fundamentals/global-inventories`)
  const balance = page.locator('#china-crude-balance')
  await balance.locator('summary').first().click()
  const chart = balance.getByRole('group', { name: /^Refinery crude processing · NBS/ })
  const canvas = chart.locator('canvas').first()
  await canvas.waitFor()
  await page.waitForFunction(() => Array.from(document.querySelectorAll('#china-crude-balance canvas'))
    .some(canvas => canvas.refineryLine?.length >= 3))
  const coords = await canvas.evaluate(canvas => canvas.refineryLine)
  assert.ok(coords[0][0] < coords.at(-1)[0] && coords[0][1] > coords.at(-1)[1])
  assert.doesNotMatch(await chart.getAttribute('aria-label'), /JODI.*intake/i)
  await chart.focus()
  await chart.press('Home')
  await chart.locator('.chart-tooltip').getByText(/processing 12\.00/).waitFor()
})

test('linked row charts pan, zoom, reset and follow the same crosshair', async () => {
  const page = await fixturePage(browser, url, { viewport: { width: 1280, height: 900 } })
  try {
    await page.route('**/api/**', route => route.fulfill({ status: 503, json: {} }))
    await page.goto(`${url}${base}charts/gallery`)
    // Charts above finish loading at any time and would move this pair between the hover and the wheel.
    await page.addStyleTag({ content: ':is(section[id], #brush > *):not(:has([data-testid="reporting-link-state"])) { display: none }' })
    const link = page.getByTestId('reporting-link-state')
    await page.getByText(/^Group: 2 charts/).waitFor()
    const first = page.getByRole('group', { name: /^Linked score\./ })
    const second = page.getByRole('group', { name: /^Linked revisions\./ })
    await first.focus()
    await first.press('ArrowRight')
    await second.locator('.chart-tooltip').filter({ hasText: /Linked revisions · 3/ }).waitFor()
    const visibleWindow = async () => (await link.textContent()).split(' · crosshair')[0]
    const full = await visibleWindow()
    await second.hover({ position: { x: 200, y: 70 } })
    await page.mouse.wheel(0, -450)
    await page.waitForFunction(full => document.querySelector('[data-testid="reporting-link-state"]').textContent.split(' · crosshair')[0] !== full, full)
    const zoomed = await visibleWindow()
    await page.mouse.wheel(280, 0)
    await page.waitForFunction(zoomed => document.querySelector('[data-testid="reporting-link-state"]').textContent.split(' · crosshair')[0] !== zoomed, zoomed)
    await page.getByRole('button', { name: 'Reset history navigator' }).last().click()
    await page.waitForFunction(full => document.querySelector('[data-testid="reporting-link-state"]').textContent.split(' · crosshair')[0] === full, full)
  } finally {
    await page.close()
  }
})

for (const theme of ['yellow', 'blue', 'green', 'red']) {
  test(`gallery renders and selects data under Graphite ${theme}`, async () => {
    const page = await fixturePage(browser, url, { viewport: { width: 390, height: 820 } })
    const errors = []
    page.on('pageerror', error => errors.push(error.message))
    await page.route('**/api/**', route => route.fulfill({ status: 503, json: {} }))
    try {
      await page.goto(`${url}${base}charts/gallery?theme=${theme}`)
      assert.equal(await page.locator('html').getAttribute('data-theme'), theme)
      const horizontal = page.getByRole('group', { name: /^Deviation\. Left/ })
      await horizontal.locator('canvas').first().waitFor()
      await horizontal.focus()
      await horizontal.press('Home')
      await horizontal.locator('.chart-tooltip').getByText(/United States/).waitFor()

      const scatter = page.getByRole('group', { name: /^Expiry selection\./ })
      await scatter.locator('canvas').first().waitFor()
      await scatter.focus()
      await scatter.press('ArrowRight')
      await scatter.locator('.chart-tooltip').getByText('Monthly expiry · 25% IV', { exact: true }).waitFor()
      await scatter.press('Enter')
      await page.getByText('Selected expiry Monthly expiry', { exact: true }).waitFor()
      assert.deepEqual(errors, [])
    } finally {
      await page.close()
    }
  })
}
