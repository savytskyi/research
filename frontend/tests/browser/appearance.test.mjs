import assert from 'node:assert/strict'
import { test } from 'node:test'
import { chromium } from 'playwright'
import { preview } from 'vite'
import { fixturePage } from './fixturePage.mjs'

const base = process.env.SR_WEB_BASE || '/'

test('Appearance persists density and the gallery previews every theme independently', async t => {
  const server = await preview({ configFile: false, base, preview: { host: '127.0.0.1', port: 0 } })
  t.after(() => server.close())
  const origin = `http://127.0.0.1:${server.httpServer.address().port}`
  const browser = await chromium.launch()
  t.after(() => browser.close())
  const page = await fixturePage(browser, origin)
  await page.route('**/api/**', route => route.fulfill({ status: 503, json: {} }))
  await page.goto(`${origin}${base}settings/appearance`)
  const root = page.locator('html')
  const compact = page.getByRole('radio', { name: 'Compact', exact: true })
  const comfortable = page.getByRole('radio', { name: 'Comfortable', exact: true })
  await compact.waitFor()
  assert(await compact.isChecked())
  assert.equal(await root.getAttribute('data-theme'), 'yellow')

  await comfortable.check()
  await page.getByRole('radio', { name: 'Graphite Green' }).check()
  await page.reload()
  await comfortable.waitFor()
  assert(await comfortable.isChecked())
  assert.equal(await root.getAttribute('data-density'), 'comfortable')
  assert.equal(await root.getAttribute('data-theme'), 'green')

  await page.getByRole('link', { name: 'UI gallery' }).click()
  const table = page.getByRole('table')
  const row = table.locator('tbody tr').first()
  await row.waitFor()
  const roomyHeight = (await row.boundingBox()).height
  const filter = page.getByRole('combobox', { name: 'Market' })
  const roomyControl = (await filter.boundingBox()).height

  await page.getByRole('button', { name: 'Compact', exact: true }).click()
  const compactHeight = (await row.boundingBox()).height
  assert(compactHeight >= 28 && compactHeight <= 32)
  assert(compactHeight < roomyHeight)
  assert((await filter.boundingBox()).height < roomyControl)
  assert.equal(await root.getAttribute('data-density'), 'comfortable')
  assert.equal(await table.evaluate(el => getComputedStyle(el).fontVariantNumeric), 'tabular-nums')
  assert.equal(await table.getByRole('columnheader', { name: 'Bid (USD)' }).evaluate(el => getComputedStyle(el).textAlign), 'right')

  const semantic = page.getByText('Bullish', { exact: true })
  const bullishColor = await semantic.evaluate(el => getComputedStyle(el).color)
  const accents = new Set()
  for (const name of ['Yellow', 'Blue', 'Green', 'Red']) {
    await page.getByRole('button', { name: `Graphite ${name}` }).click()
    accents.add(await table.evaluate(el => getComputedStyle(el).getPropertyValue('--color-accent').trim()))
    assert.equal(await semantic.evaluate(el => getComputedStyle(el).color), bullishColor)
  }
  assert.equal(accents.size, 4)
  assert.equal(await root.getAttribute('data-theme'), 'green')
  assert.equal(await page.evaluate(() => getComputedStyle(document.documentElement).fontFamily.split(',')[0]), 'Inter')
  await page.evaluate(() => document.fonts.ready)
  assert(await page.evaluate(() => document.fonts.check('400 13px Inter') && document.fonts.check('400 12px "IBM Plex Mono"')))

  await filter.selectOption('Brent')
  assert.equal(await table.locator('tbody tr').count(), 1)
  await page.getByRole('button', { name: 'Quote details' }).click()
  const dialog = page.getByRole('dialog', { name: 'Quote details' })
  await dialog.waitFor()
  await page.keyboard.press('Escape')
  await dialog.waitFor({ state: 'hidden' })
  await page.getByRole('button', { name: 'Settlement' }).click()
  await page.getByText('Settlement quotes are unavailable in this sample.').waitFor()
})

test('chart preview keeps price direction independent of all accents and density settings', async t => {
  const server = await preview({ configFile: false, base, preview: { host: '127.0.0.1', port: 0 } })
  t.after(() => server.close())
  const origin = `http://127.0.0.1:${server.httpServer.address().port}`
  const browser = await chromium.launch()
  t.after(() => browser.close())
  const page = await fixturePage(browser, origin, { viewport: { width: 1440, height: 1000 } })
  await page.route('**/api/**', route => route.fulfill({ status: 503, json: { error: 'Fixture source unavailable' } }))
  await page.goto(`${origin}${base}charts/gallery`)
  const panel = page.getByRole('region', { name: 'Price versus session reference' })
  const plot = panel.locator('[data-price-color]')
  await plot.waitFor()
  assert.equal(await plot.getAttribute('data-price-color'), '#ff6b6b')

  const brush = panel.getByRole('slider').last()
  await brush.focus()
  await brush.press('Home')
  await page.waitForFunction(() => document.querySelector('[data-price-color]')?.getAttribute('data-price-color') === '#37d39a')

  for (const density of ['Compact', 'Comfortable']) {
    await page.getByRole('button', { name: density, exact: true }).click()
    for (const name of ['Yellow', 'Blue', 'Green', 'Red']) {
      const theme = page.getByRole('button', { name: `Graphite ${name}` })
      await theme.click()
      assert.equal(await theme.getAttribute('aria-pressed'), 'true')
      assert.equal(await plot.getAttribute('data-price-color'), '#37d39a')
    }
  }

  const source = page.getByRole('region', { name: /CL front month · daily candles/ })
  await source.getByRole('alert').getByText('Fixture source unavailable').waitFor()
  const request = page.waitForRequest(/\/api\/charts\/futures-bars/)
  await source.getByRole('button', { name: 'Retry' }).click()
  await request
  await source.getByRole('alert').getByText('Fixture source unavailable').waitFor()
})
