import assert from 'node:assert/strict'
import { after, before, test } from 'node:test'
import { chromium } from 'playwright'
import { preview } from 'vite'
import { fixturePage } from './fixturePage.mjs'

const base = process.env.SR_WEB_BASE || '/'
const now = Date.UTC(2026, 11, 18, 12)
const hour = 3_600_000
const listing = {
  id: 'binance:perp:BTCUSD_PERP', symbol: 'BTCUSD_PERP', exchange: 'binance', market: 'perp',
  base: 'BTC', quote: 'USD', volumeUnit: 'contracts', oiUnit: 'contracts',
  active: true, status: 'trading', specs: {},
}
let server
let browser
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

const cases = [
  { name: 'only chart history', live: { restInterest: 789 }, current: 'Unavailable' },
  { name: 'a timestamped historical sample', live: { restInterest: 789, interestAt: now - 3 * hour },
    current: 'Unavailable', historical: '789 · 3 hours ago' },
  { name: 'zero historical open interest', live: { restInterest: 0, interestAt: now - 3 * hour },
    current: 'Unavailable', historical: '0 · 3 hours ago' },
  { name: 'zero live open interest', live: { openInterest: 0, tickerAt: now, restInterest: 789, interestAt: now - 3 * hour },
    current: '0' },
  { name: 'zero open interest from the REST ticker', ticker: { openInterest: 0, asOf: now }, live: {}, current: '0' },
]

for (const fixture of cases) {
  test(`crypto instrument open interest with ${fixture.name}`, async t => {
    const page = await fixturePage(browser, url)
    t.after(() => page.close())
    await page.clock.setFixedTime(now)
    await page.route('**/api/**', route => {
      const request = new URL(route.request().url())
      switch (request.pathname.slice(base.length)) {
        case 'api/crypto/catalog':
          return route.fulfill({ json: { listings: [{ ...listing, ticker: fixture.ticker }], selection: {} } })
        case 'api/crypto/live':
          return route.fulfill({ json: fixture.live })
        case 'api/crypto/markets': {
          const shortRange = request.searchParams.get('range') === '1d'
          return route.fulfill({ json: {
            intervalMs: shortRange ? 60_000 : 900_000,
            markets: [{
              ...listing, bars: [], funding: [], context: null,
              openInterest: shortRange ? [] : [[now - 48 * hour, 456]],
            }],
          } })
        }
        default:
          return route.fulfill({ status: 503, json: {} })
      }
    })

    await page.goto(`${url}${base}crypto/instrument?instrument=${encodeURIComponent(listing.id)}`)
    const chart = page.getByRole('region', { name: 'Open interest · contracts', exact: true })
    const current = page.locator('dt').filter({ hasText: /^Open interest · contracts$/ }).locator('+ dd')
    const historical = page.locator('dt').filter({ hasText: /^Historical open interest · contracts$/ }).locator('+ dd')

    await chart.getByText('No observations in this range.').waitFor()
    await current.filter({ hasText: fixture.current }).waitFor()
    if (fixture.historical) await historical.waitFor()

    const priceChart = page.getByRole('region', { name: 'Price and volume', exact: true })
    await priceChart.getByRole('combobox').selectOption('7d')
    await chart.getByRole('checkbox', { name: 'Binance perp · USD' }).waitFor()
    assert.equal(await current.textContent(), fixture.current)
    if (fixture.historical) {
      assert.equal(await historical.textContent(), fixture.historical)
    } else {
      assert.equal(await historical.count(), 0)
    }
  })
}
