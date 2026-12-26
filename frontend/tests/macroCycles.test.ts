import assert from 'node:assert/strict'
import test from 'node:test'
import { percentileRanks, recessionPeriods, regimes } from '../shared/macro/cycles.ts'

test('regime uses exact year-over-year levels and consecutive complete quarters', () => {
  const gdp = [
    { date: '2019-10-01', value: 100 }, { date: '2020-01-01', value: 100 },
    { date: '2020-10-01', value: 100 }, { date: '2021-01-01', value: 112.5 },
  ]
  const cpi = ['10', '11', '12', '01', '02', '03'].flatMap((month, i) => [
    { date: `${i < 3 ? 2019 : 2020}-${month}-01`, value: 100 },
    { date: `${i < 3 ? 2020 : 2021}-${month}-01`, value: i < 3 ? 125 : 112.5 },
  ])
  assert.deepEqual(regimes(gdp, cpi, false), [{
    date: '2021-01-01', growth: 12.5, inflation: 12.5, growthChange: 12.5, inflationChange: -12.5,
  }])
  assert.deepEqual(regimes(gdp, cpi.slice(0, -1), false), [])
  assert.deepEqual(regimes(gdp.filter(point => point.date !== '2020-10-01'), cpi, false), [])
})

test('published year-over-year growth and inflation rates are used directly', () => {
  const gdp = [{ date: '2025-01-01', value: 1 }, { date: '2025-04-01', value: 2 }]
  const cpi = [1, 2, 3, 4, 5, 6].map(value => ({ date: `2025-0${value}-01`, value }))
  assert.deepEqual(regimes(gdp, cpi, true), [{
    date: '2025-04-01', growth: 2, inflation: 5, growthChange: 1, inflationChange: 3,
  }])
})

test('recession bands include the final month and leave holes unshaded', () => {
  assert.deepEqual(recessionPeriods([
    { date: '2019-12-01', value: 0 }, { date: '2020-01-01', value: 1 }, { date: '2020-02-01', value: 1 },
    { date: '2020-03-01', value: null }, { date: '2020-04-01', value: 1 },
  ]), [{ start: '2020-01-01', end: '2020-03-01' }, { start: '2020-04-01', end: '2020-05-01' }])
})

test('percentile rank uses numeric observations and midpoint ties', () => {
  const points = [0, 0, 1, null, 2].map((value, i) => ({ date: `2024-0${i + 1}-01`, value }))
  assert.deepEqual([...percentileRanks(points)], [[0, 25], [1, 62.5], [2, 87.5]])
})
