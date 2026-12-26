import assert from 'node:assert/strict'
import test from 'node:test'
import { classify, correlation, macroObservations, marketPeriods, match, month, regimeCodes, rollingCorrelation, summary,
  type MarketPeriod } from '../src/sections/macro/crossAsset.ts'
import type { MarketReturns } from '../shared/macro/crossAssetMarkets.ts'
import type { VintageArchive, VintagePoint } from '../shared/macro/vintages.ts'
import type { EnergyHistory, EnergyPoint } from '../shared/types/energy.ts'

function growthArchive(frequency: 'monthly' | 'quarterly', points: VintagePoint[]): VintageArchive {
  return {
    first_date: '2022-01-01', last_as_of: '2025-01-01', checked_at: '2025-01-01T12:00:00Z',
    definition: { frequency, units: 'Percent, year over year', seasonal_adjustment: 'SA' },
    comparable: false, through: '2025-01-01', eras: [], points, observations: [], recent: [], intervals: [],
  }
}

test('only complete calendar periods compound returns and missing sessions break the drawdown path', () => {
  const market: MarketReturns = { instrument: 'fixture', label: '', basis: '', through: '2024-05-31', points: [
    ['2023-12-29', null], ['2024-01-02', 0.1], ['2024-01-31', -0.05],
    ['2024-02-01', null], ['2024-02-29', 0.3],
    ['2024-03-01', -0.03], ['2024-03-28', 0.04],
    ['2024-04-01', 0.02], ['2024-04-30', 0], ['2024-05-31', 0.03], ['2024-06-28', 0.04],
  ] }
  const rows = marketPeriods(market, 1, '2024-01-01', '2024-05-01')
  assert.deepEqual(rows.map(row => row.end), ['2024-01-31', '2024-03-28', '2024-04-30'])
  assert.ok(Math.abs(rows[0].value - 4.5) < 1e-10)
  assert.ok(Math.abs(summary(rows).drawdown! + 5) < 1e-10)
  assert.deepEqual(marketPeriods(market, 3, '2024-01-01', '2024-06-30'), [])
})

test('a quarterly return requires every component month', () => {
  const market: MarketReturns = { instrument: 'fixture', label: '', basis: '', through: '2024-06-30', points: [
    ['2023-12-29', null], ['2024-01-31', 0.1], ['2024-03-28', 0.2],
    ['2024-04-30', 0.03], ['2024-05-31', -0.02], ['2024-06-28', 0.01],
  ] }
  const rows = marketPeriods(market, 3, '2024-01-01', '2024-06-30')
  assert.deepEqual(rows.map(row => [row.start, row.end]), [['2024-03-28', '2024-06-28']])
  assert.ok(Math.abs(rows[0].value - 100 * (1.03 * 0.98 * 1.01 - 1)) < 1e-10)
})

test('first-vintage rates use the availability period and keep the published growth rate', () => {
  const cpi = growthArchive('monthly', [
    { date: '2023-01-01', value: 5, publisher_date: '2023-02-14', available: '2023-02-17',
      available_at: '2023-02-17T14:00:00Z', edition: 'fixture', time_precision: 'day' },
  ])
  const rows = macroObservations('CPIAUCSL', {}, { CPIAUCSL: cpi }, true)
  assert.deepEqual([...rows], [[month('2023-02-01'), [{
    date: '2023-01-01', value: 5, available: '2023-02-17',
  }]]])
})

test('first-vintage matching selects the newest eligible observation in the availability bucket', () => {
  const earlier = { date: '2023-01-01', value: 5, available: '2023-04-20' }
  const later = { date: '2023-04-01', value: 6, available: '2023-06-30' }
  const gdp = growthArchive('quarterly', [later, earlier])
  const observations = macroObservations('GDPC1', {}, { GDPC1: gdp }, true)
  assert.equal(observations.get(month('2023-04-01'))?.length, 2)

  const periods = ['2023-04-20', '2023-06-29', '2023-06-30', '2023-07-01'].map(start => ({
    period: month('2023-07-01'), start, end: '2023-09-29', value: 2, daily: [],
  }))
  assert.deepEqual(periods.map(row => match([row], observations, 1, 3)[0]?.point),
    [undefined, earlier, earlier, later])
})

test('displayed return dates retain offset observations on either side of the range', () => {
  const market: MarketReturns = { instrument: 'fixture', label: '', basis: '', through: '2024-02-29', points: [
    ['2023-12-29', null], ['2024-01-31', 0.1], ['2024-02-29', 0.2],
  ] }
  const periods = marketPeriods(market, 1, '2024-02-01', '2024-02-29')
  const history = { meta: { frequency: 'monthly' }, points: [
    { date: '2023-12-01', value: 4 }, { date: '2024-01-01', value: 5 },
    { date: '2024-02-01', value: 6 }, { date: '2024-03-01', value: 8 },
  ] } as EnergyHistory
  const observations = macroObservations('DGS10', { DGS10: history }, {}, false)
  assert.deepEqual([1, -1].map(lag => match(periods, observations, lag, 1).map(({ row, point, x }) =>
    [row.end, point.date, x])), [
    [['2024-02-29', '2024-01-01', 1]],
    [['2024-02-29', '2024-03-01', 2]],
  ])
})

test('first-vintage regimes require GDP and CPI to be available strictly before the starting close', () => {
  const start = (date: string) => ({ period: month('2023-08-01'), start: date, end: '2023-08-31', value: 2, daily: [] })
  const periods = [start('2023-07-29'), start('2023-07-30'), start('2023-07-31')]
  for (const [gdpAvailable, juneCpiAvailable] of [['2023-07-28', '2023-07-30'], ['2023-07-30', '2023-07-15']]) {
    const gdp = growthArchive('quarterly', [
      { date: '2023-01-01', value: 4, available: '2023-04-20' },
      { date: '2023-04-01', value: 6, available: gdpAvailable },
    ])
    const cpi = growthArchive('monthly', [
      { date: '2023-01-01', value: 4, available: '2023-02-15' },
      { date: '2023-02-01', value: 4, available: '2023-03-15' },
      { date: '2023-03-01', value: 4, available: '2023-04-15' },
      { date: '2023-04-01', value: 6, available: '2023-05-15' },
      { date: '2023-05-01', value: 6, available: '2023-06-15' },
      { date: '2023-06-01', value: 6, available: juneCpiAvailable },
    ])
    assert.deepEqual(classify('cycle', periods, {}, { GDPC1: gdp, CPIAUCSL: cpi }, true), [null, null, 0])
    assert.deepEqual(classify('growth', periods, {}, { GDPC1: gdp }, true),
      gdpAvailable === '2023-07-30' ? [null, null, 0] : [0, 0, 0])
    assert.deepEqual(classify('inflation', periods, {}, { CPIAUCSL: cpi }, true),
      juneCpiAvailable === '2023-07-30' ? [null, null, 0] : [0, 0, 0])
    assert.deepEqual(classify('cycle', periods, {}, { GDPC1: gdp }, true), [null, null, null])
    assert.deepEqual(classify('cycle', periods, {}, { CPIAUCSL: cpi }, true), [null, null, null])
  }
})

test('retrospective single-series regimes only use their own evidence', () => {
  const history = (points: EnergyPoint[]) => ({ points } as EnergyHistory)
  const gdp = history([
    { date: '2023-01-01', value: 100 }, { date: '2023-04-01', value: 100 },
    { date: '2024-01-01', value: 104 }, { date: '2024-04-01', value: 106 },
  ])
  const cpi = history(Array.from({ length: 6 }, (_, index) => {
    const suffix = `-0${index + 1}-01`
    return [{ date: `2023${suffix}`, value: 100 }, { date: `2024${suffix}`, value: index < 3 ? 106 : 104 }]
  }).flat())
  const periods = [{ period: month('2024-05-01'), start: '2024-04-30', end: '2024-05-31', value: 2, daily: [] }]
  assert.deepEqual(regimeCodes('growth'), ['GDPC1'])
  assert.deepEqual(regimeCodes('inflation'), ['CPIAUCSL'])
  assert.deepEqual(regimeCodes('cycle'), ['GDPC1', 'CPIAUCSL'])
  assert.deepEqual(classify('growth', periods, { GDPC1: gdp }, {}, false), [0])
  assert.deepEqual(classify('inflation', periods, { CPIAUCSL: cpi }, {}, false), [1])
  assert.deepEqual(classify('cycle', periods, { GDPC1: gdp }, {}, false), [null])
  assert.deepEqual(classify('cycle', periods, { CPIAUCSL: cpi }, {}, false), [null])
  assert.deepEqual(classify('cycle', periods, { GDPC1: gdp, CPIAUCSL: cpi }, {}, false), [1])
})

test('lead and lag match exact calendar periods and rolling estimates do not bridge gaps', () => {
  const rows: MarketPeriod[] = Array.from({ length: 8 }, (_, i) => ({
    period: i + 10, start: '', end: '', daily: [], value: i,
  }))
  const observations = new Map(rows.filter(row => row.period !== 13)
    .map(row => [row.period - 1, [{ value: row.value, date: '' }]]))
  const pairs = match(rows, observations, 1, 1)
  assert.equal(pairs.length, 7)
  assert.equal(correlation(pairs), 1)
  assert.equal(correlation(pairs.slice(0, 5)), null)
  assert.ok(rollingCorrelation(pairs, 1, 6).every(row => row.value === null))
})
