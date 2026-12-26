import assert from 'node:assert/strict'
import { mkdir, mkdtemp, readFile, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { dailyFuturesStatus, loadCommodities, loadCopperBenchmark } from '../server/markets/commodities.ts'
import { fileDatasetBackend, setDatasetBackend } from '../server/storage/datasets.ts'
import { monthlyComparison, ratioDistribution, rollingCorrelation } from '../src/sections/commodities/metalsRelationships.ts'
import { allAreas, locate, placementOf, redirectOf } from '../src/sections/registry.ts'

test('futures coverage shows the latest connection failure and retains the known deferred backfill', () => {
  const first = { started_at: '2026-12-10', status: 'ok', products: { NG: { status: 'ok', backfill_deferred: 6 } } }
  const latest = { started_at: '2026-12-11', status: 'failed', error: 'IBKR client ID in use', checked_at: '2026-12-11' }
  assert.deepEqual(dailyFuturesStatus('NG', first, latest), {
    checkedAt: '2026-12-11', status: 'failed', error: 'IBKR client ID in use', deferred: 6, expectedSession: null
  })
})

test('the Copper selector opens its area and the benchmark has a direct route', () => {
  const home = '/commodities/copper'
  assert.equal(locate(home).market?.home, home)
  assert.equal(locate(`${home}/price`).market?.id, 'copper')
  assert.equal(placementOf(`${home}/price`)?.entry.label, 'Global copper price')
  assert.equal(redirectOf(`${home}/price`), null)
})

test('commodity positioning embeds the existing COT pages and preserves their direct URLs', () => {
  for (const [market, code] of [['copper', '085692'], ['natural-gas', '023651']]) {
    const path = `/commodities/${market}/positioning`
    assert.equal(locate(path).market?.id, market)
    const area = allAreas.find(candidate => candidate.base === `/commodities/${market}`)
    const subject = area?.sections.flatMap(section => section.entries).find(entry => entry.id === 'positioning')
    assert.ok(subject?.kind === 'subject')
    const block = subject.blocks[0]
    assert.ok(block.kind === 'route' && block.secondary)
    for (const view of ['managed-money', 'open-interest']) {
      const legacyUrl = `/cot/cftc-${code}/${view}`
      assert.ok(block.tabs.some(tab => tab.path === legacyUrl))
      assert.equal(locate(legacyUrl).market?.id, 'oil')
      assert.equal(placementOf(legacyUrl)?.block?.id, 'cot-views')
    }
  }
})

test('IMF benchmarks use the publisher feed and leave retained FRED data in place', async (t) => {
  const root = await mkdtemp(join(tmpdir(), 'oil-copper-'))
  setDatasetBackend(fileDatasetBackend)
  t.after(async () => {
    setDatasetBackend(null)
    await rm(root, { recursive: true, force: true })
  })
  const archive = join(root, 'data/clean/fred')
  const history = join(root, 'data/clean/macro_market')
  const path = join(archive, 'copper_monthly.csv')
  const retained = 'observation_date,PCOPPUSDM\n2025-01-01,8000.125\n'
  await mkdir(archive, { recursive: true })
  await writeFile(path, retained)
  const pending = await loadCopperBenchmark(root)
  assert.equal(pending.syncStatus, 'unavailable')
  assert.deepEqual(pending.points, [])

  await mkdir(history, { recursive: true })
  await writeFile(join(history, 'imf_commodity_prices.json'), JSON.stringify({
    series: { 'G001.PCOPP.USD.M': { points: {
      '2026-02-01': { value: null },
      '2026-01-01': { value: 9000.5 },
    } } },
  }))
  const { meta, points } = await loadCopperBenchmark(root)
  assert.equal(meta.sourceShort, 'IMF')
  assert.equal(meta.sourceCode, 'PCOPP')
  assert.deepEqual(points, [
    { date: '2026-01-01', value: 9000.5 }, { date: '2026-02-01', value: null },
  ])
  assert.equal(await readFile(path, 'utf8'), retained)
})

test('each new futures route stays in its own commodity and legacy COT pages retain their home', () => {
  for (const [market, symbol] of [['natural-gas', 'NG'], ['copper', 'HG'], ['gold', 'GC'], ['silver', 'SI']]) {
    const home = `/commodities/${market}`
    assert.equal(locate(home).market?.id, market)
    assert.equal(locate(`${home}/futures`).market?.id, market)
    assert.equal(placementOf(`${home}/futures`)?.entry.label, `${symbol} futures`)
    assert.equal(redirectOf(`${home}/futures`), null)
  }
  for (const [metal, code] of [['gold', '088691'], ['silver', '084691']]) {
    assert.equal(placementOf(`/commodities/${metal}/price`)?.entry.kind, 'page')
    assert.equal(locate(`/commodities/${metal}/positioning`).market?.id, metal)
    assert.equal(placementOf(`/commodities/${metal}/drivers`)?.entry.id, 'drivers')
    assert.equal(locate(`/cot/cftc-${code}/open-interest`).market?.id, 'oil')
  }
})

test('gold and silver read one stored monthly benchmark table with independent gaps', async (t) => {
  const root = await mkdtemp(join(tmpdir(), 'oil-metals-'))
  setDatasetBackend(fileDatasetBackend)
  t.after(async () => {
    setDatasetBackend(null)
    await rm(root, { recursive: true, force: true })
  })
  const folder = join(root, 'data/clean/world_bank')
  await mkdir(folder, { recursive: true })
  await mkdir(join(root, 'state'))
  await writeFile(join(folder, 'pink_sheet_metals.csv'), 'observation_date,gold,silver\n1960-01-01,35.031,0.93\n1960-02-01,35.061,\n')
  await writeFile(join(root, 'state/world_bank_pink_sheet.json'), '{"status":"error","last_success_at":"1960-03-05T00:00:00Z"}')
  for (const [metal, values] of [['gold', [35.031, 35.061]], ['silver', [0.93, null]]] as const) {
    const data = await loadCommodities(root, `${metal}/benchmark`)
    assert.ok('points' in data)
    assert.equal(data.meta.unit, 'USD/troy oz')
    assert.equal(data.meta.frequency, 'monthly')
    assert.equal(data.meta.checkedAt, '1960-03-05T00:00:00Z')
    assert.equal(data.syncStatus, 'error')
    assert.deepEqual(data.points.map(point => point.value), values)
  }
  await assert.rejects(loadCommodities(root, 'platinum/benchmark'), /not found/)
})

test('agricultural futures and CFTC tabs are reachable from each crop', () => {
  for (const [crop, root, code] of [['corn', 'ZC', '002602'], ['wheat', 'ZW', '001602'], ['soybeans', 'ZS', '005602']]) {
    const home = `/commodities/${crop}`
    assert.equal(locate(home).market?.id, crop)
    assert.equal(placementOf(`${home}/futures`)?.entry.label, `${root} futures`)
    assert.equal(placementOf(`${home}/fundamentals`)?.entry.label, 'Crop fundamentals')
    assert.equal(placementOf(`${home}/price`)?.entry.label, 'Monthly benchmark prices')
    const entry = placementOf(`${home}/positioning`)?.entry
    assert.ok(entry?.kind === 'subject')
    const block = entry.blocks[0]
    assert.ok(block.kind === 'route')
    assert.ok(block.tabs.some(tab => tab.path === `/cot/cftc-${code}/open-interest`))
  }
})

test('CBOT daily chart preserves units on the Python front series', async () => {
  const { loadFuturesBars } = await import('../server/charts/chartBars.ts')
  const result = await loadFuturesBars('', 'ZC', '1d', async () => JSON.stringify({
    ok: true, data: { bars: [{ t: '2026-12-15T00:00:00Z', contract: 'ZCH27', c: 442 }],
      coverageStart: '2026-12-15', holidayGaps: [], missingSessions: [], missingFrontBars: [], revisedBars: 0 }
  }))
  assert.equal(result.unit, 'US¢/bu')
  assert.deepEqual(result.bars.map(bar => bar.contract), ['ZCH27'])
})

test('metals fundamentals resolve to their market and are also listed in Data Explorer', () => {
  for (const metal of ['copper', 'gold', 'silver']) {
    const path = `/commodities/${metal}/fundamentals`
    assert.equal(locate(path).market?.id, metal)
    assert.equal(placementOf(path)?.entry.id, 'fundamentals')
    assert.equal(redirectOf(path), null)
  }
  assert.ok(allAreas.find(area => area.id === 'explorer')?.sections.some(section => section.entries.some(entry =>
    entry.kind === 'subject' && entry.blocks.some(block => block.kind === 'route' && block.id === 'explore-metals'))))
})

test('metals relationships share current Macro data and average available publisher observations', async (t) => {
  const root = await mkdtemp(join(tmpdir(), 'oil-metals-relationships-'))
  setDatasetBackend(fileDatasetBackend)
  t.after(async () => {
    setDatasetBackend(null)
    await rm(root, { recursive: true, force: true })
  })
  const publisher = join(root, 'data/clean/us_macro')
  const bank = join(root, 'data/clean/world_bank')
  await mkdir(publisher, { recursive: true })
  await mkdir(bank, { recursive: true })
  await writeFile(join(publisher, 'real_yield_10y_daily.csv'),
    'observation_date,DFII10\n2005-01-03,1\n2005-01-04,.\n2005-01-05,3\n2005-03-01,2.5\n')
  await writeFile(join(bank, 'pink_sheet_metals.csv'), 'observation_date,gold,silver\n2005-01-01,423,6.6\n')
  await mkdir(join(root, 'state'))
  await writeFile(join(root, 'state/metals_charts.json'), '{"market":{},"points":{},"revisions":[]}')
  await writeFile(join(publisher, 'inflation_breakeven_10y_daily.csv'),
    'observation_date,T10YIE\n2005-01-03,2\n2005-01-04,3\n')
  const gold = await loadCommodities(root, 'gold/relationships')
  assert.ok('factors' in gold)
  assert.deepEqual(gold.factors.find(factor => factor.code === 'DFII10')?.points,
    [{ date: '2005-01-01', value: 2 }, { date: '2005-03-01', value: 2.5 }])
  const silver = await loadCommodities(root, 'silver/relationships')
  assert.ok('silver' in silver)
  assert.deepEqual(silver.silver, [{ date: '2005-01-01', value: 6.6 }])
  const breakeven = silver.factors.find(factor => factor.code === 'T10YIE')
  assert.deepEqual(breakeven?.points, [{ date: '2005-01-01', value: 2.5 }])
  assert.equal(breakeven?.latestObservation, '2005-01-04')
  assert.equal(breakeven?.derived, false)

  await writeFile(join(root, 'state/metals_charts.json'), JSON.stringify({ points: {}, revisions: [], market: {
    'data/clean/world_bank/pink_sheet_metals.csv': 'observation_date,gold,silver\n2005-01-01,423,6.6\n',
    'data/clean/us_macro/treasury_yield_10_daily.csv': 'observation_date,DGS10\n2005-01-03,3\n2005-01-04,8\n',
    'data/clean/us_macro/real_yield_10y_daily.csv': 'observation_date,DFII10\n2005-01-03,1\n'
  } }))
  const legacy = await loadCommodities(root, 'silver/relationships')
  assert.ok('factors' in legacy)
  const fallback = legacy.factors.find(factor => factor.code === 'T10YIE')
  assert.deepEqual(fallback?.points, [{ date: '2005-01-01', value: 2 }])
  assert.equal(fallback?.latestObservation, '2005-01-03')
  assert.equal(fallback?.derived, true)
})

test('metals charts and revision requests read the published snapshot', async (t) => {
  const root = await mkdtemp(join(tmpdir(), 'oil-metals-publication-'))
  t.after(() => rm(root, { recursive: true, force: true }))
  const state = join(root, 'state')
  await mkdir(state)
  const point = { metal: 'copper', metric: 'mine', period: '2025-01-01', value: 23000000 }
  await writeFile(join(state, 'metals_charts.json'), JSON.stringify({
    points: { copper: [point] },
    revisions: [point, { ...point, metal: 'gold', value: 3300 }],
  }))
  assert.deepEqual(await loadCommodities(root, 'copper/fundamentals'), { points: [point], revisions: [] })
  const query = new URLSearchParams({ metric: 'mine', period: '2025-01-01' })
  assert.deepEqual(await loadCommodities(root, 'copper/fundamentals', query), { points: [], revisions: [point] })
})

test('monthly metals correlations reset at gaps and preserve negative yield levels', () => {
  const values = [100, 110, 132, 145, 150]
  const dates = ['2025-01-01', '2025-02-01', '2025-03-01', '2025-05-01', '2025-06-01']
  const rows = monthlyComparison(dates.map((date, i) => ({ date, value: values[i] })),
    dates.map((date, i) => ({ date, value: [-0.5, -0.6, -0.8, -0.9, -1.1][i] })))
  assert.deepEqual(rows[3], { date: '2025-04-01', metal: null, driver: null })
  const results = rollingCorrelation(rows, 2, false)
  assert.ok(Math.abs((results[2].value ?? 0) + 1) < 1e-10)
  assert.deepEqual(results.slice(3).map(row => row.value), [null, null, null])
  assert.equal(rollingCorrelation(rows, 2, true)[2].value, null)
})

test('ratio percentiles use only paired positive benchmark months', () => {
  const stats = ratioDistribution([
    { date: '2025-01-01', metal: 100, driver: 10 },
    { date: '2025-02-01', metal: 120, driver: 0 },
    { date: '2025-03-01', metal: 140, driver: 10 },
    { date: '2025-04-01', metal: 150, driver: null }
  ])
  assert.equal(stats.count, 2)
  assert.equal(stats.bands[1].value, 12)
  assert.equal(stats.rank, 75)
  assert.deepEqual(stats.latest, { date: '2025-03-01', value: 14 })
})

test('Bank Participation uses the latest whole edition and instrument-specific open interest', async (t) => {
  const root = await mkdtemp(join(tmpdir(), 'oil-bank-participation-'))
  setDatasetBackend(fileDatasetBackend)
  t.after(async () => {
    setDatasetBackend(null)
    await rm(root, { recursive: true, force: true })
  })
  const folder = join(root, 'data/clean/cftc')
  const source = 'https://www.cftc.gov/MarketReports/BankParticipation/deadec25f'
  await mkdir(folder, { recursive: true })
  await writeFile(join(folder, 'bank_participation_futures.csv'), [
    'observation_date,market,bank_group,long,short,open_interest,long_percent,short_percent,sha256,first_seen_at,source_url',
    `2025-12-02,GC,us,40,20,200,,,new,2025-12-19T10:00:00Z,${source}`,
    '2025-12-02,GC,non_us,*,0,,,,new,2025-12-19T10:00:00Z,',
    '2025-12-02,GC,total,70,20,,,,new,2025-12-19T10:00:00Z,',
    '2025-12-02,GC,us,200,100,1000,,,old,2025-12-17T22:00:00Z,',
    '2025-12-02,GC,non_us,30,0,,,,old,2025-12-17T22:00:00Z,',
    '2024-08-06,GC,us,8,2,,4,1,aug,2025-12-19T00:00:00Z,',
    '2025-12-02,SI,us,1,4,50,,,new,2025-12-19T10:00:00Z,',
  ].join('\n'))
  await writeFile(join(folder, 'bank_participation_gross_options.csv'), [
    'observation_date,market,bank_group,long_calls,short_calls,call_open_interest,long_puts,short_puts,put_open_interest,sha256,first_seen_at',
    '2025-12-02,GC,us,10,20,100,10,5,50,option,2025-12-18T10:00:00Z',
  ].join('\n'))

  const gold = await loadCommodities(root, 'gold/bank-participation')
  assert.ok('futures' in gold)
  assert.deepEqual(gold.futures.map(row => row.date), ['2024-08-06', '2025-12-02'])
  assert.deepEqual(gold.futures[0].groups.us?.futures, {
    long: 8, short: 2, net: 6, longShare: 4, shortShare: 1, netShare: null,
  })
  assert.equal(gold.futures[0].scheduledPublication, null)
  const december = gold.futures[1]
  assert.equal(december.scheduledPublication, '2025-12-17')
  assert.equal(december.firstSeen, '2025-12-19T10:00:00Z')
  assert.equal(december.sourceUrl, source)
  assert.equal(december.groups.us?.futures?.netShare, 10)
  assert.deepEqual(december.groups.non_us?.futures, {
    long: null, short: 0, net: null, longShare: null, shortShare: 0, netShare: null,
  })
  assert.equal(december.groups.total?.futures?.longShare, 35)

  const [options] = gold.gross_options
  assert.deepEqual(options.openInterest, { calls: 100, puts: 50 })
  assert.equal(options.groups.us?.calls?.netShare, -10)
  assert.equal(options.groups.us?.puts?.netShare, 10)
  assert.equal(options.groups.us?.futures, undefined)

  const silver = await loadCommodities(root, 'silver/bank-participation')
  assert.ok('futures' in silver)
  assert.equal(silver.futures[0].groups.us?.futures?.net, -3)
  assert.deepEqual(silver.gross_options, [])
  for (const metal of ['gold', 'silver']) {
    const path = `/commodities/${metal}/bank-participation`
    assert.equal(locate(path).market?.id, metal)
    assert.equal(placementOf(path)?.block?.id, 'bank-participation')
    const explorer = allAreas.find(area => area.id === 'explorer')
    assert.ok(explorer?.sections.some(section => section.entries.some(entry => entry.kind === 'subject'
      && entry.blocks.some(block => block.kind === 'route' && block.tabs.some(tab => tab.path === path)))))
  }
})
