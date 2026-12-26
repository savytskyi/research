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
  server = await preview({ configFile: false, base, preview: { host: '127.0.0.1', port: 0 } })
  url = `http://127.0.0.1:${server.httpServer.address().port}`
  browser = await chromium.launch()
})

after(async () => {
  await browser?.close()
  if (server) await new Promise(resolve => server.httpServer.close(resolve))
})

const definition = (id, kind, unit = '', parameters = []) => ({ id, kind, category: 'technical', description: id, timeframes: ['1h', '1d'], instruments: [], parameters,
  output: { type: 'number', unit }, availability: 'at the bar close', history: 'Stored bars', owner: 'core', version: 1 })
const cross = { signal: 'technical.macd_cross', params: {} }
const catalog = {
  version: 1, extensions: [], outcomes: [], signals: [definition('technical.macd_cross', 'event'), definition('technical.rsi', 'feature', '0-100')],
  executions: [{ id: 'execution.bar_price', description: '', owner: 'core', parameters: [] }],
  templates: [{ id: 'macd', name: 'MACD crossover', description: 'Example', strategy: { long: { entry: { all: [cross] }, exit: { any: [cross] } } } }],
}
const instruments = ['CL', 'NG'].map(symbol => ({ id: `futures:${symbol}`, symbol, alias: symbol, name: symbol, asset_class: 'Commodity futures', timeframes: ['1h', '1d'] }))
const metrics = total => ({ first: '2026-01-02T22:00:00Z', last: '2026-03-02T22:00:00Z', trading_days: 40, final_equity: 101000, total_return: total, annualized_return: 6, annualized_volatility: 9,
  sharpe: 0.7, sortino: 1.1, max_drawdown: -2, time_in_market: 30, average_exposure: 20, maximum_exposure: 70, turnover: 4, trades: 1, long: 1, win_rate: 100, profit_factor: null,
  expectancy: 985, expectancy_pct: 1.4, average_win: 985, average_loss: null, average_win_pct: 1.4, average_loss_pct: null, gross: 1000, slippage: 10, commission: 5, net: 985 })

function result({ strategy, name = null, strategy_id = null, strategy_version = null }, id) {
  const period = { start: '2026-01-02T00:00:00Z', strategy: metrics(1), benchmark: metrics(-3), carried_in: 0 }
  const evidence = { holds: true, value: 1, event_time: '2026-01-05T22:00:00Z', computed: '2026-01-05T22:00:00Z' }
  return {
    id, name, strategy_id, strategy_version, created_at: '2026-03-03T00:00:00Z', code_revision: null, config_sha256: 'a'.repeat(64), result_sha256: 'b'.repeat(64),
    config: { ...strategy, price_timeframe: '1d', from: '1990-01-01T00:00:00Z', to: '2026-03-03T00:00:00Z', as_of: '2026-03-03T00:00:00Z', limits: { max_exposure_pct: 100 }, costs: { per_unit: 2.5, bps: 0 },
      execution: { model: 'execution.bar_price', params: {}, roll: 'roll', max_gap: '1d' } },
    periods: { all: period, in_sample: period, out_of_sample: { ...period, strategy: metrics(-4) } }, limits: [['warning', '1 trades are too few to tell skill from luck.']],
    terms: { unit: 'contract', currency: 'USD', quote_unit: 'USD/bbl', point_value: 1000, tick: 0.01, lot: 1 }, calendar: { basis: 'sessions', per_year: 252 },
    curve: { start: period.start, time: ['2026-01-02T22:00:00Z', '2026-03-02T22:00:00Z'], equity: [100000, 101000], benchmark: [100000, 97000], drawdown: [0, -2], benchmark_drawdown: [0, -3] },
    returns: { monthly: [{ period: '2026-01', value: 1 }], annual: [{ period: '2026', value: 1 }] }, benchmark_returns: { monthly: [], annual: [{ period: '2026', value: -3 }] },
    distribution: { edges: [1, 2], counts: [1] }, skipped: { below_minimum_size: 2 }, depleted: false, notes: ['A note.'],
    coverage: { decisions: 40, gaps: 0, longest_gap_hours: 0, prices: { bars: 40, first: '2026-01-02T00:00:00Z', last: '2026-03-02T00:00:00Z' }, rules: {} },
    trades: [{ number: 1, side: 'long', units: 1, entry_time: '2026-01-05T23:00:00Z', exit_time: '2026-01-07T23:00:00Z', exit_bar_start: '2026-01-07T23:00:00Z', exit_inside_bar: false, entry_price: 70, exit_price: 71,
      entry_contract: 'CL 2026-02', exit_contract: 'CL 2026-02', rolls: [], stop: null, target: null, gross: 1000, slippage: 10, commission: 5, net: 985, return_pct: 1.4, reason: 'signal', same_bar: null,
      size_reduced: false, bars: 2, unobserved_hours: 0, entry_conditions: [evidence], exit_conditions: [evidence] }],
  }
}

async function open(t, width, path) {
  const page = await fixturePage(browser, url, { viewport: { width, height: 900 } })
  t.after(() => page.close())
  const seen = { errors: [], requests: [], writes: [], saved: [], runs: new Map() }
  page.on('pageerror', error => seen.errors.push(error.message))
  await page.route('**/api/**', route => {
    const request = route.request()
    const target = new URL(request.url()).pathname.slice(base.length - 1)
    const body = request.postData() ? request.postDataJSON() : null
    const reply = (json, status = 200) => route.fulfill({ status, json })
    if (target === '/api/quantlab/signals') return reply(catalog)
    if (target === '/api/quantlab/signals/instruments') return reply(instruments)
    if (target === '/api/quantlab/signals/backtest') {
      seen.requests.push(body)
      const id = String(seen.requests.length).padStart(32, '0')
      seen.runs.set(id, result(body, id))
      return reply({ id, status: 'queued' }, 202)
    }
    const run = seen.runs.get(target.split('/').at(-1))
    if (target.startsWith('/api/quantlab/signals/jobs/')) return reply({ id: run.id, status: 'complete', result: run })
    if (target === '/api/quantlab/backtests') return reply({ runs: [...seen.runs.values()].map(item => ({ ...item, currency: 'USD' })) })
    if (target.startsWith('/api/quantlab/backtests/')) return reply(run)
    if (target.startsWith('/api/quantlab/strategies')) {
      if (request.method() === 'GET') return reply({ saved: seen.saved })
      seen.writes.push([request.method(), body])
      const [item = { id: 's1', name: body.name, updated_at: '2026-03-03T00:00:00Z', versions: [] }] = seen.saved
      seen.saved = [{ ...item, versions: [...item.versions, { version: item.versions.length + 1, strategy: body.strategy }] }]
      return reply(seen.saved[0])
    }
    if (target === '/api/quantlab/signals/bars') return reply({ instrument: body.instrument, timeframe: '1d', provenance: { source: 'Fixture' },
      start: ['2026-01-05T23:00:00Z', '2026-01-06T23:00:00Z', '2026-01-07T23:00:00Z'], end: ['2026-01-06T22:00:00Z', '2026-01-07T22:00:00Z', '2026-01-08T22:00:00Z'],
      open: [70, 70, 71], high: [72, 72, 72], low: [69, 69, 69], close: [70, 71, 71], volume: [1, 1, 1], contract: [null, null, null] })
    return reply({}, 503)
  })
  await page.goto(`${url}${base}${path}`)
  return { page, seen }
}

const fits = async page => {
  const size = await page.evaluate(() => [document.documentElement.scrollWidth, document.documentElement.clientWidth])
  assert.ok(size[0] <= size[1], `Document is ${size[0]}px at ${size[1]}px`)
}

for (const width of [390, 1280]) {
  test(`a strategy is built, tested and saved in versions at ${width}px`, async t => {
    const { page, seen } = await open(t, width, 'quantlab/strategies')
    await page.getByRole('button', { name: 'MACD crossover' }).click()
    const entry = page.getByRole('group', { name: 'Enter long when' })
    await entry.getByRole('button', { name: 'Add condition' }).click()
    assert.equal(await page.getByRole('button', { name: 'Run backtest' }).isDisabled(), true)
    await entry.getByRole('button', { name: /RSI/ }).click()
    await entry.getByLabel('Value (0-100)').fill('35')
    await entry.getByLabel('Value (0-100)').blur()
    await entry.getByRole('button', { name: 'Move RSI up' }).click()
    await entry.getByLabel('Enter long when: how conditions combine').selectOption('any')
    const summary = page.getByRole('region', { name: 'Summary' })
    await summary.getByText('Enter long CL when RSI is below 35 or MACD cross, on 1D bars.').waitFor()

    await page.getByRole('button', { name: 'Save', exact: true }).click()
    await page.getByText('Version 1', { exact: true }).waitFor()
    await page.getByRole('button', { name: 'Run backtest' }).click()
    await page.getByRole('region', { name: 'Performance by period' }).waitFor()
    assert.deepEqual(seen.requests[0].strategy.long.entry, { any: [{ signal: 'technical.rsi', params: {}, op: '<', value: 35 }, cross] })
    assert.deepEqual([seen.requests[0].strategy_id, seen.requests[0].strategy_version], ['s1', 1])
    await page.getByText('too few to tell skill from luck').waitFor()
    await page.getByRole('button', { name: 'Show trade 1' }).click()
    const trade = page.getByRole('region', { name: 'Trade 1' })
    await trade.getByText('Conditions at entry').waitFor()
    await trade.locator('canvas').first().waitFor()
    await fits(page)

    await entry.getByRole('button', { name: 'Remove MACD cross' }).click()
    await page.getByRole('button', { name: 'Save new version' }).click()
    await page.getByText('Version 2', { exact: true }).waitFor()
    assert.deepEqual(seen.writes.map(([method]) => method), ['POST', 'PATCH'])
    assert.deepEqual(seen.errors, [])
  })

  test(`strategies are compared across timeframes at ${width}px`, async t => {
    const { page, seen } = await open(t, width, 'quantlab/backtests')
    await page.getByLabel('MACD crossover').check()
    await page.getByRole('button', { name: '1H', exact: true }).click()
    await page.getByRole('button', { name: '1D', exact: true }).click()
    await page.getByRole('button', { name: 'Run 2 backtests' }).click()
    const table = page.getByRole('region', { name: 'Compared backtests' })
    await table.waitFor()
    assert.deepEqual(seen.requests.map(item => item.strategy.timeframe), ['1h', '1d'])
    await table.getByText('Out-of-sample return').waitFor()
    await page.getByRole('button', { name: 'Close comparison' }).click()
    await page.getByLabel(/^Select MACD crossover, CL 1H/).check()
    await page.getByRole('button', { name: 'Compare 1 selected' }).click()
    await table.waitFor()
    await fits(page)
    assert.deepEqual(seen.errors, [])
  })
}
