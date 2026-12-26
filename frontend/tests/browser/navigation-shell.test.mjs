import assert from 'node:assert/strict'
import { mkdir } from 'node:fs/promises'
import { join } from 'node:path'
import { after, before, test } from 'node:test'
import { chromium } from 'playwright'
import { preview } from 'vite'
import { fixturePage } from './fixturePage.mjs'

const base = process.env.SR_WEB_BASE || '/'
const screenshots = process.env.SR_SHELL_SCREENSHOTS
let origin
let browser
let server

before(async () => {
  server = await preview({ configFile: false, base, preview: { host: '127.0.0.1', port: 0 } })
  origin = `http://127.0.0.1:${server.httpServer.address().port}`
  browser = await chromium.launch()
  if (screenshots) await mkdir(screenshots, { recursive: true })
})

after(async () => {
  await browser?.close()
  await server?.close()
})

const routeUrl = (path = '') => `${origin}${base}${path}`
const oilLevels = ['Asset classes', 'Commodities: commodity', 'Oil areas', 'Overview pages']

const now = '2026-12-20T08:30:00Z'
const run = {
  tier: 'fast', description: 'Fixture collection', focused: false, pid: 123, started_at: now,
  finished_at: null, updated_at: now, alive: true,
  steps: [
    { step: 'prices.py', status: 'failed', expected_seconds: 30, duration_seconds: 30 },
    { step: 'positions.py', status: 'running', expected_seconds: 120, started_at: now }
  ]
}

const pricing = {
  id: 'pricing', name: 'Prices', revision: 2, last_updated: now, data_through: '2026-12-18',
  publication: null, collection: { rule: 'Daily settlement', last_success: now }
}

const marketPulse = {
  generatedAt: now, horizon: 'swing',
  wti: { value: 64.32, unit: 'USD/bbl', date: '2026-12-18', change: 0.41, pctChange: 0.64,
    source: 'Fixture', basis: 'settlement', link: '/pricing' },
  overview: [
    { key: 'physical', label: 'Physical markets', reading: 'mixed', state: 'Mixed confirmation', confidence: 'medium' },
    { key: 'inventories', label: 'Inventories', reading: 'bullish', state: 'Stocks tightened', confidence: 'medium' },
    { key: 'structure', label: 'Market structure', reading: 'neutral', state: 'Curve little changed', confidence: 'medium' },
  ].map(item => ({ ...item, counts: { bullish: 0, bearish: 0, neutral: 0 }, evidence: [], warnings: [] })),
  quality: { reading: 'good', summary: 'Synthetic data for shell verification.', sources: [], gaps: [] },
  changes: [], changeStats: { candidates: 0, shown: 0, outsideHorizon: 0, staleShown: 0 },
  evidence: { bullish: [], bearish: [], mixed: [], balance: 'Mixed readings', lean: 'mixed' },
  catalysts: [], releases: [], implications: []
}

async function setup(t, options) {
  const page = await fixturePage(browser, origin, options)
  page.setDefaultTimeout(15_000)
  await page.clock.setFixedTime(new Date(now))
  t.after(() => page.close())
  let acknowledged = false
  let running = true
  const requests = new Map()
  await page.route('**/*', route => {
    const path = '/' + new URL(route.request().url()).pathname.slice(base.length)
    if (!path.startsWith('/api/')) return route.fallback()
    requests.set(path, (requests.get(path) ?? 0) + 1)
    const fixtures = {
      '/api/chart-reads': { baseline: { pricing: acknowledged ? 2 : 1 }, charts: {}, pages: {} },
      '/api/data-sources/freshness': {
        generated_at: now, catalog: {}, sources: { pricing }
      },
      '/api/market-pulse': marketPulse,
      '/api/what-changed': {
        generatedAt: now, window: 'latest', items: [],
        sources: [{ id: 'pricing', status: 'ok', label: 'Prices', latest: pricing.data_through, link: '/pricing' }],
        assessment: null, dimensions: [], thresholds: { low: 50, medium: 80, high: 95 }, suppressed: 0
      },
      '/api/sync-progress': { now, runs: running ? [run] : [] },
      '/api/sync-status': {
        status: { started_at: now, finished_at: now, model_requested: false, failed: [{ step: 'prices.py', exit: 1 }] },
        qualityFailures: [], qualityReportAt: null
      },
      '/api/recovery/manual': { attention: 1 },
      '/api/recovery/summary': { actions: 2 }
    }
    const json = fixtures[path]
    return json ? route.fulfill({ json }) : route.fulfill({ status: 503, json: {} })
  })
  return { page, requests, acknowledge: () => { acknowledged = true }, finish: () => { running = false } }
}

function nav(page, name) {
  return page.getByRole('navigation', { name, exact: true })
}

async function capture(page, name) {
  if (!screenshots) return
  await page.evaluate(() => document.fonts.ready)
  await page.screenshot({ path: join(screenshots, `${name}.png`) })
}

test('Oil shows four levels, with independent unread controls and a persistent sidebar preference', async t => {
  const { page, acknowledge } = await setup(t, { viewport: { width: 1440, height: 900 } })
  await page.goto(routeUrl('what-changed'))
  const names = ['Commodities', 'Oil', 'Overview', 'What changed']
  for (const [index, label] of names.entries()) {
    const level = nav(page, oilLevels[index])
    assert.equal(await level.getByRole('link', { name: label, exact: true }).getAttribute('aria-current'), 'page')
    await level.getByRole('button', { name: `New or revised data in ${label}. Show what changed`, exact: true }).waitFor()
  }
  const boxes = await Promise.all(oilLevels.slice(0, 3).map(name => nav(page, name).boundingBox()))
  assert(boxes[0].y < boxes[1].y && boxes[1].y < boxes[2].y)
  assert.equal(boxes[0].height, 42)
  assert(boxes.slice(1).every(box => box.height >= 30 && box.height <= 34))
  const dot = nav(page, 'Oil areas').getByRole('button', { name: 'New or revised data in Overview. Show what changed', exact: true })
  await dot.focus()
  await page.keyboard.press('Enter')
  await page.getByRole('tooltip').filter({ hasText: 'Since your last view' }).waitFor()
  assert.equal(new URL(page.url()).pathname, `${base}what-changed`)
  await page.keyboard.press('Escape')
  await page.getByRole('tooltip').waitFor({ state: 'hidden' })
  await page.getByRole('heading', { name: 'No meaningful changes' }).waitFor()
  assert.equal(await page.title(), 'What changed in the oil market | Savytskyi Research')
  await capture(page, 'oil-four-levels-desktop')

  await page.getByRole('button', { name: 'Hide pages' }).click()
  await page.reload()
  await page.getByRole('button', { name: 'Show pages' }).waitFor()
  assert.equal(await nav(page, 'Overview pages').count(), 0)
  await page.getByRole('button', { name: 'Show pages' }).click()
  await nav(page, 'Overview pages').getByRole('link', { name: 'Market Pulse' }).click()
  await page.waitForURL(routeUrl())
  await page.getByText('Synthetic data for shell verification.', { exact: true }).waitFor()
  assert.equal(await page.title(), 'What is moving the oil market | Savytskyi Research')
  await capture(page, 'oil-market-pulse')
  await page.goBack()
  await page.waitForURL(routeUrl('what-changed'))
  await page.goForward()
  await page.waitForURL(routeUrl())
  acknowledge()
  const readsLoaded = page.waitForResponse(response => response.url().endsWith('/api/chart-reads'))
  await page.reload()
  await readsLoaded
  await dot.waitFor({ state: 'hidden' })
  assert.equal(await page.getByRole('button', { name: /New or revised data in (Commodities|Oil|Overview)\./ }).count(), 0)
})

test('the registry supplies only relevant rows, and legacy deep links and keyboard search still work', async t => {
  const { page } = await setup(t, { viewport: { width: 1152, height: 850 } })
  const cases = [
    ['commodities', 'Commodities', ['Commodities: commodity'], null],
    ['commodities/natural-gas', 'Commodities', ['Commodities: commodity'], 'Natural gas pages'],
    ['equities/research', 'Equities', [], 'Research pages'],
    ['macro/fixed-income', 'Macro', ['Macro areas'], 'Fixed income pages'],
    ['crypto/btc/overview', 'Crypto', ['Crypto: asset'], 'BTC markets pages'],
    ['options/chains', 'Options', [], 'Options research pages'],
    ['market-depth/sessions', 'Market Depth', [], 'Historical sessions pages'],
    ['settings/appearance', null, [], 'Administration pages']
  ]
  for (const [path, asset, rows, pages] of cases) {
    await page.goto(routeUrl(path))
    await nav(page, 'Asset classes').waitFor()
    if (asset) assert.equal(await nav(page, 'Asset classes').getByRole('link', { name: asset, exact: true }).getAttribute('aria-current'), 'page')
    else assert.equal(await nav(page, 'Tools').getByRole('link', { name: 'Administration' }).getAttribute('aria-current'), 'page')
    const labels = await page.locator('header nav').evaluateAll(nodes => nodes.map(node => node.getAttribute('aria-label')))
    assert.deepEqual(labels, ['Asset classes', 'Tools', ...rows], path)
    if (pages) await nav(page, pages).waitFor()
    else assert.equal(await page.locator('#desktop-pages').count(), 0)
  }

  await page.goto(routeUrl('eia/cushing?fixture=1#cushing'))
  await page.waitForURL(url => url.pathname.endsWith('/desk/fundamentals/us-inventories'))
  const link = new URL(page.url())
  assert.equal(link.searchParams.get('at'), '/eia/cushing?fixture=1#cushing')
  assert.equal(link.hash, '#eia-stocks')
  await nav(page, 'Breadcrumb').getByText('US weekly stocks (EIA)', { exact: true }).waitFor()
  await page.getByRole('heading', { name: 'US inventories', level: 1 }).waitFor()
  assert.equal(await page.title(), 'US inventories | Savytskyi Research')
  assert.equal(await nav(page, 'Fundamentals pages').getByRole('link', { name: 'US inventories' }).getAttribute('aria-current'), 'page')

  await page.keyboard.press('Control+k')
  const search = page.getByRole('searchbox', { name: 'Search pages' })
  assert(await search.evaluate(el => el === document.activeElement))
  await search.fill('What changed')
  await page.keyboard.press('Enter')
  await page.waitForURL(routeUrl('what-changed'))
  await page.goBack()
  await page.waitForURL(link.href)
})

test('navigation fits narrow windows and the footer exposes the existing sync details without another request', async t => {
  const { page, requests, finish } = await setup(t, { viewport: { width: 390, height: 850 }, isMobile: true })
  await page.goto(routeUrl('what-changed'))
  await page.getByRole('button', { name: 'Show pages' }).click()
  await nav(page, 'Overview pages').getByRole('link', { name: 'Assessment & physical confirmation' }).waitFor()
  const search = page.getByRole('searchbox', { name: 'Search pages' })
  await page.keyboard.press('Control+k')
  await search.fill('Market Pulse')
  await page.getByRole('button', { name: /^Market Pulse/ }).waitFor()
  await page.keyboard.press('Escape')
  for (const width of [320, 390, 768, 1024, 1152]) {
    await page.setViewportSize({ width, height: 850 })
    assert(await page.locator('header').evaluate(el => el.scrollWidth <= document.documentElement.clientWidth), `Header overflow at ${width}px`)
    assert.equal(await nav(page, 'Oil areas').getByRole('link').count(), 7)
  }
  await page.setViewportSize({ width: 390, height: 850 })
  await capture(page, 'oil-narrow-expanded')
  const footer = page.locator('footer')
  const status = footer.getByRole('status')
  await status.getByText('Sync running', { exact: true }).waitFor()
  assert(await status.getByText('1 failed', { exact: true }).isVisible())
  assert(await status.getByText(/~.* left/).isVisible())
  assert(await status.getByText(/^20%$/).isVisible())
  assert(await footer.getByRole('link', { name: 'Manual data sources requiring attention: 1' }).isVisible())
  const progressRequests = requests.get('/api/sync-progress')
  const statusRequests = requests.get('/api/sync-status')
  await footer.getByRole('button', { name: 'Sync details' }).click()
  const dialog = page.getByRole('dialog', { name: 'Synchronization details' })
  await dialog.getByRole('button', { name: 'Show steps' }).click()
  assert(await dialog.getByText('prices.py', { exact: true }).isVisible())
  await capture(page, 'sync-details-narrow')
  await page.keyboard.press('Escape')
  await dialog.waitFor({ state: 'hidden' })
  assert.equal(requests.get('/api/sync-progress'), progressRequests)
  assert.equal(requests.get('/api/sync-status'), statusRequests)

  finish()
  await page.reload()
  await footer.getByRole('alert').getByText('Sync failure', { exact: true }).waitFor()
  assert(await footer.getByText('1 failed', { exact: true }).isVisible())
})

for (const width of [320, 1280]) {
  test(`sync status can be unpinned and pinned at ${width}px`, async t => {
    const height = 720
    const { page } = await setup(t, { viewport: { width, height } })
    await page.goto(routeUrl('what-changed'))
    const footer = page.locator('footer')
    const unpin = footer.getByRole('button', { name: 'Unpin sync banner' })
    const pin = footer.getByRole('button', { name: 'Pin sync banner', exact: true })
    await footer.getByText('Sync running', { exact: true }).waitFor()
    await page.locator('main').evaluate(main => { main.style.minHeight = '200vh' })

    const initial = await footer.boundingBox()
    assert(initial.y >= 0 && initial.y + initial.height <= height)
    assert(initial.x >= 0 && initial.x + initial.width <= width)
    await page.evaluate(() => window.scrollTo(0, 360))
    assert.equal((await footer.boundingBox()).y, initial.y)
    await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight))
    const disclaimer = await page.getByText(/^Research context only/).boundingBox()
    const footerTop = (await footer.boundingBox()).y
    assert(disclaimer.y >= 0 && disclaimer.y + disclaimer.height <= footerTop + 1,
      `Disclaimer ends at ${disclaimer.y + disclaimer.height}px, footer starts at ${footerTop}px`)

    await unpin.click()
    await page.evaluate(() => window.scrollTo(0, 0))
    assert((await footer.boundingBox()).y >= height)
    await page.evaluate(() => window.scrollTo(0, document.documentElement.scrollHeight))
    await pin.click()
    await page.evaluate(() => window.scrollTo(0, 0))
    assert.equal((await footer.boundingBox()).y, initial.y)
  })
}
