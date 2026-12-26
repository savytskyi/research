import type { MarketReturns } from '../shared/macro/crossAssetMarkets.ts'
import type { MacroCatalog } from '../shared/macro/indicators.ts'
import assert from 'node:assert/strict'
import { mkdtempSync, rmSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join, resolve } from 'node:path'
import test from 'node:test'
import { loadMacro, macroCatalog, macroHistory } from '../server/macro/macro.ts'
import { rankSeries, searchChartDatasets } from '../server/charts/chartDatasets.ts'
import { energyCatalog } from '../server/energy/energy.ts'
import { NotPublishedError } from '../server/infra/notPublished.ts'
import { freshness } from '../shared/lib/energyIntegrity.ts'
import { formatValue } from '../shared/lib/format.ts'
import type { EnergyHistory, EnergySeries } from '../shared/types/energy.ts'
import { energyDb, stopEnergyWorkers } from '../server/energy/energyDb.ts'
import { comparable, macroTimeseries, matchingCurveDates, rateDifference } from '../src/sections/macro/history.ts'
import { vintageUrl, type VintageArchive } from '../shared/macro/vintages.ts'
import { publishEnergy, type FixtureSeries } from './energyFixture.ts'

test('yield curves and differentials use only exact observation dates', () => {
  const left = [{ date: '2025-01-02', value: 4.5 }, { date: '2025-01-03', value: 4.25 }]
  const right = [{ date: '2025-01-03', value: 2.5 }, { date: '2025-01-04', value: 2.75 }]
  assert.deepEqual(matchingCurveDates([left, right]), ['2025-01-03'])
  assert.deepEqual(rateDifference(left, right), [{ date: '2025-01-03', value: 1.75 }])
  assert.deepEqual(rateDifference(left, [{ date: '2025-01-03', value: null }]), [{ date: '2025-01-03', value: null }])
})

test('FX levels keep their native quote direction and display four decimals', () => {
  assert.equal(formatValue(1.0841, 'USD per EUR'), '1.0841 USD per EUR')
  const history: EnergyHistory = { meta: {
    id: 'eurusd', title: 'EUR/USD', source: 'FRED', source_series_id: 'DEXUSEU', metric: 'exchange_rate',
    frequency: 'daily', unit: 'USD per EUR',
  } as EnergySeries, warnings: [], points: [
    { date: '2026-12-04', value: 1.08 }, { date: '2026-12-05', value: null },
    { date: '2026-12-07', value: 1.09 }, { date: '2026-12-14', value: 1.12 },
  ] }
  const returns = macroTimeseries([{ history, label: 'EUR/USD' }], 'pct_change').series[0].source.value
  assert.ok(Math.abs((returns[1] ?? 0) - (1.09 / 1.08 - 1) * 100) < 1e-10)
  assert.equal(returns[2], null)
})

test('H.10 daily observations remain current between weekly releases', () => {
  const meta = { source: 'Federal Reserve Board', source_series_id: 'DEXUSEU', frequency: 'daily',
    stale_after_days: 12, summary: { latest_date: '2026-11-30' } } as EnergySeries
  assert.equal(freshness(meta, Date.parse('2026-12-10')).freshness_status, 'fresh')
  const archive = freshness({ ...meta, source: 'FRED' }, Date.parse('2026-12-10'))
  assert.equal(archive.sync_status, 'retired')
  assert.equal(archive.freshness_status, 'missing')
  assert.equal(freshness(meta, Date.parse('2026-12-16')).freshness_status, 'stale')
  assert.equal(freshness({ ...meta, source_series_id: 'DGS10', stale_after_days: 7 }, Date.parse('2026-12-10')).freshness_status, 'stale')
})

test('macro catalog and histories end to end across a publication change', async () => {
  const root = mkdtempSync(join(tmpdir(), 'oil-macro-'))
  const growth: FixtureSeries = {
    source: 'World Bank', name: 'NY.GDP.MKTP.KD.ZG', title: 'U.S. GDP growth', country: 'US',
    commodity: 'economy', product: 'economy', unit: '%', metric: 'gdp_growth', frequency: 'annual',
    metadata: { world_bank_source_id: 2 }, points: [['2024-01-01', 2.5]],
  }
  const euroArea: FixtureSeries = { ...growth, title: 'Euro area GDP growth', country: null, region: 'Euro area', points: [['2024-01-01', 1]] }
  const irrelevant: FixtureSeries = {
    source: 'FRED', name: 'DHHNGSP', title: 'Henry Hub', country: 'US',
    commodity: 'gas', product: 'natural_gas', unit: 'USD/MMBtu', metric: 'price', frequency: 'daily',
    points: [['2024-01-01', 2.8]],
  }
  const rate: FixtureSeries = {
    ...irrelevant, name: 'DFF', title: 'Effective federal funds rate', commodity: 'economy',
    product: 'economy', unit: '%', metric: 'rate',
  }
  const differentProvider = { ...growth, source: 'FRED', title: 'Same provider code outside its configured source' }
  const otherSeries = [euroArea, irrelevant, rate, differentProvider]
  try {
    assert.equal((await macroCatalog(root)).generation, null)
    const { ids } = publishEnergy(root, [growth, ...otherSeries])
    const catalog = await macroCatalog(root)
    assert.equal(catalog.series.length, 3)
    const retiredRate = catalog.series.find(item => item.source === 'FRED' && item.source_series_id === 'DFF')
    assert.equal(retiredRate?.sync_status, 'retired')
    assert.ok(!catalog.series.some(item => item.title === differentProvider.title))
    const [firstGrowth, secondGrowth] = catalog.series.filter(item => item.source === 'World Bank')
    assert.equal(firstGrowth.metadata.world_bank_source_id, 2)
    assert.ok(!('summary' in firstGrowth))
    assert.ok(comparable(firstGrowth, secondGrowth))
    assert.ok(!comparable(firstGrowth, { ...secondGrowth, frequency: 'quarterly' }))
    assert.ok(!comparable(firstGrowth, { ...secondGrowth, unit: 'USD' }))
    assert.ok(!comparable(firstGrowth, { ...secondGrowth, metadata: { world_bank_source_id: 11 } }))
    assert.equal((await searchChartDatasets(root, 'NY.GDP.MKTP.KD.ZG')).datasets.length, 2)
    const published = await energyCatalog(root, false)
    const expected = rankSeries(published.series.filter(row => row.source !== 'FRED'), 'gdp', 2).map(row => `energy:${row.id}`)
    assert.equal(expected.length, 2)
    assert.deepEqual((await searchChartDatasets(root, 'gdp', 2)).datasets.map(row => row.id), expected)
    const historyParams = (id: string, generation = catalog.generation!) => new URLSearchParams({ id, generation: String(generation) })
    publishEnergy(root, [{ ...growth, points: [['2024-01-01', 2.75]] }, ...otherSeries])
    const newer = await macroCatalog(root)
    assert.notEqual(newer.generation, catalog.generation)
    const first = await macroHistory(root, historyParams(ids[growth.title!]))
    const second = await macroHistory(root, historyParams(ids[growth.title!], newer.generation!))
    assert.deepEqual(first?.points, [{ date: '2024-01-01', value: 2.5 }])
    assert.deepEqual(second?.points, [{ date: '2024-01-01', value: 2.75 }])
    assert.deepEqual(macroTimeseries([{ history: second!, label: 'United States' }]).series[0].source.value, [2.75])
    const archived = await macroHistory(root, historyParams(ids[rate.title!]))
    assert.equal(archived?.meta.sync_status, 'retired')
    assert.deepEqual(archived?.points, [])
    assert.equal(await macroHistory(root, historyParams(ids[irrelevant.title!])), null)
    assert.equal((await loadMacro(root, new URL('http://localhost/api/macro/history?id=bad&generation=1'))).status, 404)
  } finally {
    stopEnergyWorkers()
    rmSync(root, { recursive: true, force: true })
  }
})

test('policy cycles join moves between holds and split on reversals and missing observations', async () => {
  const { policyCycles } = await import('../shared/macro/policy.ts')
  const points = [2, 2.25, 2.25, 2.75, 2.5, null, 2.5, 2.25].map((value, i) => ({
    date: `2026-${String(i + 1).padStart(2, '0')}-01`, value,
  }))
  assert.deepEqual(policyCycles(points, 45), [
    { start: '2026-08-01', end: '2026-08-01', from: 2.5, to: 2.25, direction: 'Easing' },
    { start: '2026-05-01', end: '2026-05-01', from: 2.75, to: 2.5, direction: 'Easing' },
    { start: '2026-02-01', end: '2026-04-01', from: 2, to: 2.75, direction: 'Tightening' },
  ])
})

test('Fed odds use calendar-day weights and withhold unsupported estimates', async () => {
  const { nextFedOdds } = await import('../shared/macro/policy.ts')
  const now = new Date('2026-12-10T18:00:00Z')
  const bar = { product: 'ZQ', conId: 1, contract: 'ZQZ26', session: '2026-12-09', start: '2026-12-01',
    end: '2027-01-01', price: 96, implied: (16 * 4 + 15 * 3.875) / 31, volume: 200 } as const
  const effr = Array.from({ length: 8 }, (_, i) => ({ date: `2026-12-0${i + 1}`, value: 4 }))
  const meeting = {
    event: 'us-fed', date: '2026-12-16', scheduled_at: '2026-12-16T19:00:00Z', publisher_timezone: 'America/New_York',
    reference: null, title: null, meeting_start: null, actual: null, previous: null, tentative: true,
    source: 'Federal Reserve', source_url: 'https://www.federalreserve.gov/monetarypolicy/fomccalendars.htm',
  }
  const calendar = { updated_at: now.toISOString(), events: {}, releases: [meeting], total: 1, unavailable: [] }
  const estimate = nextFedOdds([bar], effr, calendar, now)
  assert.equal(estimate?.change, 'Cut')
  assert.equal(estimate?.probability, .5)
  assert.equal(estimate?.after, 3.875)
  assert.equal(nextFedOdds([{ ...bar, implied: 3.5 }], effr, calendar, now), null)
  assert.equal(nextFedOdds([{ ...bar, volume: 0 }], effr, calendar, now), null)
  assert.equal(nextFedOdds([{ ...bar, session: '2026-12-01' }], effr, calendar, now), null)
  assert.equal(nextFedOdds([bar, { ...bar, conId: 2 }], effr, calendar, now), null)
  assert.equal(nextFedOdds([bar], effr.slice(1), calendar, now), null)
  assert.equal(nextFedOdds([bar], effr, { ...calendar, unavailable: ['us-fed'] }, now), null)
  assert.equal(nextFedOdds([bar], effr, { ...calendar, releases: [
    { ...meeting, date: '2026-12-08', scheduled_at: '2026-12-08T19:00:00Z' }, meeting,
  ] }, now), null)
})

test('macro archive API retains edition precision and excludes unavailable observations', async () => {
  const root = mkdtempSync(join(tmpdir(), 'oil-macro-vintages-'))
  const series: FixtureSeries = {
    source: 'FRED', name: 'PAYEMS', country: 'US', commodity: 'economy', product: 'economy',
    metric: 'employment', frequency: 'monthly', unit: 'thousand people',
    metadata: { fred_units: 'Thousands of Persons', fred_seasonal_adjustment: 'SA' },
    points: [['2024-01-01', 125], ['2024-02-01', 220], ['2024-03-01', 313]],
  }
  try {
    const { ids, summary } = publishEnergy(root, [series], { python: `
from datetime import date
from backend.markets.macro_market.publisher_vintages import Edition, Reading, retain

def reading(period, value, units='Thousands of Persons', first=False):
    return Reading('PAYEMS', period, value, units, 'CES total nonfarm, seasonally adjusted', first)

editions = [
    Edition('release 1', date(2024, 2, 2), (reading('2024-01-01', '100000', 'Persons', True),),
            'timestamp', '2024-02-02T13:30:00Z'),
    Edition('snapshot', date(2024, 2, 29), (reading('2024-01-01', '120'),), 'month'),
    Edition('release 2', date(2024, 3, 10), (reading('2024-01-01', '125'), reading('2024-02-01', '220', first=True)),
            'timestamp', '2024-03-10T12:30:00Z'),
]
for edition in editions:
    retain(root, 'BLS-test', 'https://www.bls.gov/archive', edition.label.encode(), [edition])
` })
    const fetchArchive = async (mode: string, day = '') => {
      const url = new URL(vintageUrl(ids.PAYEMS, Number(summary!.generation), mode, day), 'http://localhost')
      const response = await loadMacro(root, url)
      assert.equal(response.status, 200, JSON.stringify(response.body))
      return response.body as VintageArchive
    }
    const catalog = await loadMacro(root, new URL('/api/macro/catalog', 'http://localhost'))
    assert.equal(catalog.status, 200)
    assert.equal((catalog.body as MacroCatalog).series.find(row => row.id === ids.PAYEMS)?.publisher_vintage_records, 4)
    const original = await fetchArchive('asof', '2024-02-04')
    assert.deepEqual(original.points.map(row => row.value), [100000])
    assert.equal(original.definition?.units, 'Persons')
    assert.equal(original.comparable, false)
    const snapshot = await fetchArchive('asof', '2024-03-01')
    assert.deepEqual(snapshot.points.map(row => row.value), [120])
    assert.equal(snapshot.points[0].time_precision, 'month')
    const revised = await fetchArchive('asof', '2024-03-10')
    assert.deepEqual(revised.points.map(row => row.value), [125, 220])
    assert.equal(revised.comparable, true)
    assert.deepEqual((await fetchArchive('asof', '2024-05-01')).points, [])
    assert.deepEqual((await fetchArchive('intervals', '2024-03-01')).intervals, [])
    assert.deepEqual((await fetchArchive('original')).points.map(row => row.publisher_date), ['2024-03-10'])
    assert.equal((await loadMacro(root, new URL(vintageUrl(ids.PAYEMS, Number(summary!.generation), 'asof', '2024-02-30'), 'http://localhost'))).status, 400)
  } finally {
    stopEnergyWorkers()
    rmSync(root, { recursive: true, force: true })
  }
})
test('Cross-Asset pins FX and spot returns to the study publication end to end', async () => {
  const root = mkdtempSync(join(tmpdir(), 'oil-cross-asset-'))
  const previousRuntime = process.env.SR_RUNTIME_ROOT
  const previousPython = process.env.PYTHON
  process.env.SR_RUNTIME_ROOT = root
  process.env.PYTHON = resolve(import.meta.dirname, '../../.venv/bin/python')
  const growth: FixtureSeries = {
    source: 'World Bank', name: 'NY.GDP.MKTP.KD.ZG', country: 'US',
    commodity: 'economy', product: 'economy', unit: '%', metric: 'gdp_growth', frequency: 'annual',
    metadata: { world_bank_source_id: 2 }, points: [['2024-01-01', 2]],
  }
  const fx: FixtureSeries = {
    source: 'Federal Reserve Board', name: 'DEXUSEU', country: 'US',
    commodity: 'economy', product: 'economy', metric: 'exchange_rate', frequency: 'daily', unit: 'USD per EUR',
    points: [['2024-01-02', 1], ['2024-01-03', 1.25]],
  }
  const spot: FixtureSeries = {
    source: 'EIA', name: 'RWTC', country: 'US', metric: 'price', frequency: 'daily', unit: 'USD/bbl',
    points: [['2024-01-02', 50], ['2024-01-03', 75]],
  }
  const returns = (instrument: string, generation?: number | string) => {
    const url = new URL('http://localhost/api/macro/market-returns')
    url.searchParams.set('instrument', instrument)
    if (generation != null) url.searchParams.set('generation', String(generation))
    return loadMacro(root, url)
  }
  const dailyReturn = (response: Awaited<ReturnType<typeof returns>>) => {
    assert.equal(response.status, 200)
    const { points } = response.body as MarketReturns
    return points.find(([day]) => day === '2024-01-03')?.[1]
  }
  try {
    assert.deepEqual(((await returns('eurusd')).body as MarketReturns).points, [])
    await assert.rejects(returns('eurusd', 1), NotPublishedError)
    const { ids } = publishEnergy(root, [growth, fx, spot], { python: 'store.db.storage.database("system").migrate()' })
    const a = (await macroCatalog(root)).generation!
    assert.equal(dailyReturn(await returns('eurusd', a)), .25)
    assert.equal(dailyReturn(await returns('wti_spot', a)), .5)
    const independent = await returns('eth_usd', a)
    assert.equal(independent.status, 200)
    assert.match((independent.body as MarketReturns).basis, /Kraken ETH\/USD/)
    assert.equal((independent.body as MarketReturns).generation, undefined)

    publishEnergy(root, [
      { ...growth, points: [['2024-01-01', 3]] },
      { ...fx, points: [['2024-01-02', 1], ['2024-01-03', 1.5]] },
      { ...spot, points: [['2024-01-02', 50], ['2024-01-03', 100]] },
    ])
    const b = (await macroCatalog(root)).generation!
    assert.notEqual(b, a)
    const history = await macroHistory(root, new URLSearchParams({ id: ids[growth.name], generation: String(b) }))
    assert.equal(history?.points[0].value, 3)
    const revised = await Promise.all([returns('eurusd', b), returns('wti_spot', b)])
    assert.deepEqual(revised.map(dailyReturn), [.5, 1])
    assert.deepEqual(revised.map(({ body }) => (body as MarketReturns).generation), [b, b])
    assert.equal((await returns('eurusd')).body, revised[0].body)
    assert.equal((await returns('eth_usd', b)).body, independent.body)

    // Bypass the warm HTTP cache to check that the reader still honors an older pin.
    const historical = await energyDb(root).request<MarketReturns>('macro_market_returns', { instrument: 'eurusd', generation: a })
    assert.equal(historical.generation, a)
    assert.equal(dailyReturn({ status: 200, body: historical }), .25)
    assert.equal((await returns('wti_spot', 'invalid')).status, 400)
    await assert.rejects(returns('wti_spot', b + 1), NotPublishedError)
  } finally {
    if (previousRuntime === undefined) delete process.env.SR_RUNTIME_ROOT
    else process.env.SR_RUNTIME_ROOT = previousRuntime
    if (previousPython === undefined) delete process.env.PYTHON
    else process.env.PYTHON = previousPython
    stopEnergyWorkers()
    rmSync(root, { recursive: true, force: true })
  }
})
