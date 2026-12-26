import assert from 'node:assert/strict'
import test from 'node:test'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { equitiesResponse } from '../server/markets/equities.ts'
import { placementOf, searchAll } from '../src/sections/registry.ts'
import { toChart, type EquityBar, type EquitySeries, type Listing, type ResearchPeriod } from '../src/sections/equities/data.ts'
import { dailyRatios, filingRatio, missingDays, statementNote } from '../src/sections/equities/valuation.ts'

test('the equity instrument directory and detail share a single navigation placement', () => {
  assert.equal(placementOf('/equities/instruments')?.entry.id, 'equities-catalog')
  assert.equal(placementOf('/equities/instruments/301')?.entry.id, 'equities-catalog')
  assert.ok(searchAll('instruments').some(({ entry }) => entry.id === 'equities-catalog'))
})

test('chart columns use the selected OHLC basis and keep missing volume separate from zero', () => {
  const item: Listing = {
    id: '301', name: 'Apple Inc.', symbol: 'AAPL', kind: 'stock', venue: 'XNAS', currency: 'USD',
    timezone: 'America/New_York', references: {}
  }
  const series: EquitySeries = {
    key: 'fmp:split_adjusted:publisher:AAPL', provider: 'fmp', reference: 'AAPL',
    basis: 'split_adjusted', session: 'publisher', interval: '1d', first_date: '2026-12-07', last_date: '2026-12-08'
  }
  const row: EquityBar = {
    date: '2026-12-07', time: Date.UTC(2026, 11, 7), open: 100, high: 101, low: 99, close: 100,
    adjusted_close: 96, volume: null, observed_at: '2026-12-08T15:00:00Z'
  }
  const chart = toChart(item, series, [row, { ...row, time: Date.UTC(2026, 11, 8), volume: 0 }])
  assert.equal(chart.meta.timeBasis, 'period')
  assert.deepEqual(chart.close, [100, 100])
  assert.deepEqual(chart.volume, [null, 0])
  assert.equal(toChart(item, { ...series, interval: '1m' }, [row]).meta.timeBasis, 'instant')
})

test('equities middleware rejects invalid routes, queries and methods before launching Python', async () => {
  const url = (suffix: string) => new URL(`http://localhost/api/equities/${suffix}`)
  assert.equal((await equitiesResponse('/unused', url('instruments'), 'POST')).status, 405)
  assert.equal((await equitiesResponse('/unused', url('unknown'), 'GET')).status, 404)
  assert.equal((await equitiesResponse('/unused', url('instrument?id=301&id=302'), 'GET')).status, 400)
})

test('equity collection is discoverable in administration and requires a dashboard connection for writes', async () => {
  assert.equal(placementOf('/equities/collection')?.entry.id, 'collection')
  const manage = new URL('http://localhost/api/equities/manage')
  assert.equal((await equitiesResponse('/unused', manage, 'GET')).status, 405)
  assert.equal((await equitiesResponse('/unused', manage, 'POST')).status, 403)
})

test('the volatility API serves default charts without opening storage', async t => {
  const root = await mkdtemp(join(tmpdir(), 'oil-volatility-'))
  t.after(() => rm(root, { recursive: true, force: true }))
  await mkdir(join(root, 'state'))
  const spy = { id: 'spy', enabled: true }
  const aapl = { id: 'aapl', enabled: false }
  const point = { date: '2026-12-09', iv: 17.5 }
  const metrics = { percentile_count: 252, iv_percentile: 60, rank_count: 252, iv_rank: 50, iv_high: 25, iv_low: 10 }
  const projected = { ...point, lookbacks: { 252: [252, 60, 50, 25, 10], 63: [63, 55, 39, 21, 12] } }
  await writeFile(join(root, 'state', 'equity_volatility_charts.json'), JSON.stringify({
    expected: '2026-12-09', lookbacks: [63, 252], instruments: [spy, aapl],
    history: { spy: [projected], aapl: [projected] }
  }))
  const url = new URL('http://localhost/api/equities/volatility')
  assert.deepEqual(await equitiesResponse(root, url, 'GET'), {
    status: 200, body: { expected: '2026-12-09', instruments: [spy], history: {} }
  })
  url.searchParams.set('ids', 'aapl,spy')
  assert.deepEqual(await equitiesResponse(root, url, 'GET'), {
    status: 200, body: { expected: '2026-12-09', instruments: [aapl, spy], history: { aapl: [{ ...point, ...metrics }], spy: [{ ...point, ...metrics }] } }
  })
  url.searchParams.set('ids', 'spy')
  url.searchParams.set('percentile', '63')
  assert.deepEqual(await equitiesResponse(root, url, 'GET'), {
    status: 200, body: { expected: '2026-12-09', instruments: [spy],
      history: { spy: [{ ...point, ...metrics, percentile_count: 63, iv_percentile: 55 }] } }
  })
})

test('valuation views show the filing-date multiple or the reason it is missing', () => {
  const period: ResearchPeriod = {
    frequency: 'annual', fiscal_year: 2024, quarter: null, start: '2023-10-01', end: '2024-09-28', filed: '2024-11-01',
    accession: 'a', form: '10-K', metrics: { pe: 99 },
    filing_valuation: { date: '2024-11-04', price: 222.01, pe: 35.8, ev_ebitda: null, reasons: { ev_ebitda: 'not_positive' } },
  }
  assert.deepEqual(filingRatio(period, 'pe'), { value: 35.8 })
  assert.match(filingRatio(period, 'ev_ebitda').reason!, /loss/)
  const withheld = filingRatio({ ...period, filing_valuation: { reason: 'multiple_share_classes' } }, 'pe')
  assert.equal(withheld.value, null)
  assert.match(withheld.reason!, /several securities/)
})

test('daily ratios keep missing days as gaps and count their reasons', () => {
  const history = { points: [
    { date: '2024-11-01', pe: null, market_cap: 3e12, reasons: { pe: 'not_positive' } },
    { date: '2024-11-04', pe: 35.8, market_cap: 3.4e12, reasons: {} },
  ] }
  assert.deepEqual(dailyRatios(history, 'pe', 'P/E', '×').value, [null, 35.8])
  assert.deepEqual(dailyRatios(history, 'market_cap', 'Market capitalization', 'USD bn').value, [3000, 3400])
  assert.deepEqual(missingDays(history, 'pe').map(row => row.days), [1])
  assert.deepEqual(missingDays(history, 'market_cap'), [])
})

test('a withheld net income explains itself in the statement table', () => {
  const row = { metrics: { profit_including_minorities: 100 } } as unknown as ResearchPeriod
  assert.match(statementNote(row, 'net_income')!, /minority interests/)
  assert.equal(statementNote({ ...row, metrics: { ...row.metrics, net_income: 80 } }, 'net_income'), undefined)
  assert.equal(statementNote(row, 'revenue'), undefined)
})
