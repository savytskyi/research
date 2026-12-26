import assert from 'node:assert/strict'
import { test } from 'node:test'
import riskIntel from '../../config/risk_intel.json' with { type: 'json' }
import { cotWeeklyChange } from '../shared/lib/cotChanges.ts'
import { midpointPercentile } from '../shared/lib/stats.ts'
import type { TimePoint } from '../shared/types/data.ts'
import { COT_SPOT_MAX_LAG_DAYS, cotPriceObservation, matchCotPrices } from '../src/lib/cotInterpretation.ts'

const observation = (start: TimePoint, end: TimePoint) => cotPriceObservation([
  { date: '2025-01-07', price: 99, managedNet: 99 },
  start,
  { date: '2025-01-21', price: 3, managedNet: 3 },
  { date: '2025-01-28', price: 3, managedNet: 3 },
  { date: '2025-02-04', price: 3, managedNet: 3 },
  end
])

const start = { date: '2025-01-14', price: 2, priceDate: '2025-01-14', managedNet: 2 }
const end = { date: '2025-02-11', price: 4, priceDate: '2025-02-11', managedNet: 4 }

test('COT comparison needs five reports and both endpoints for each series', () => {
  assert.match(cotPriceObservation([start, end]), /unavailable.*Five reports/)
  assert.match(observation({ ...start, price: null }, end), /unavailable.*endpoint/)
  assert.match(observation(start, { ...end, price: undefined }), /unavailable.*endpoint/)
  assert.match(observation({ ...start, managedNet: null }, end), /unavailable.*endpoint/)
  assert.match(observation(start, { ...end, managedNet: NaN }), /unavailable.*endpoint/)
  assert.match(observation(start, { ...end, priceDate: start.priceDate }), /unavailable.*endpoint/)
})

test('COT comparison identifies flat legs, including zero-valued endpoints', () => {
  assert.match(observation({ ...start, price: 0 }, { ...end, price: 0 }), /^Price was flat/)
  assert.match(observation({ ...start, managedNet: 0 }, { ...end, managedNet: 0 }), /^Managed-money net was flat/)
  assert.match(observation(start, { ...end, price: 2, managedNet: 2 }), /both flat/)
})

test('COT comparison distinguishes same-sign and opposite-sign changes', () => {
  assert.match(observation(start, end), /same direction/)
  assert.match(observation(start, { ...end, price: 1, managedNet: 1 }), /same direction/)
  assert.equal(observation(start, { ...end, managedNet: 1 }), 'Price rose while managed-money net fell')
  assert.equal(observation(start, { ...end, price: 1 }), 'Price fell while managed-money net rose')
})

test('COT midpoint percentile weights all ties and partial ties as Risk Intelligence does', () => {
  assert.equal(midpointPercentile(5, [5, 5, 5, 5]), 50)
  assert.equal(midpointPercentile(2, [1, 2, 2, 2]), 62.5)
  assert.equal(midpointPercentile(4, [1, 2, 3, 4]), 87.5)
})

test('COT midpoint percentile accepts a single valid report and requires a current value', () => {
  assert.equal(midpointPercentile(2, [2]), 50)
  assert.equal(midpointPercentile(2, []), null)
  assert.equal(midpointPercentile(2, [NaN]), null)
  assert.equal(midpointPercentile(null, [2]), null)
  assert.equal(midpointPercentile(2, [1, 2, NaN]), 75)
})

test('COT price comparison requires adjacent reports and accepts holiday shifts', () => {
  assert.match(observation(start, { ...end, date: '2025-02-18' }), /unavailable.*consecutive reports/)
  assert.match(observation(start, { ...end, date: '2025-02-14', priceDate: '2025-02-14' }), /same direction/)
})

test('COT weekly change uses adjacent report endpoints and honors the published value', () => {
  const prior = { date: '2025-01-14', managedNet: 6 }
  const holiday = { date: '2025-01-24', managedNet: 0 }
  assert.equal(cotWeeklyChange(prior, holiday, 'managedNet'), -6)
  assert.equal(cotWeeklyChange(prior, holiday, 'managedNet', -5), -5)
  assert.equal(cotWeeklyChange(prior, holiday, 'managedNet', null), null)
  assert.equal(cotWeeklyChange(prior, { ...holiday, date: '2025-01-25' }, 'managedNet', -5), null)
  assert.equal(cotWeeklyChange(prior, { ...holiday, date: prior.date }, 'managedNet'), null)
  assert.equal(cotWeeklyChange(prior, { ...holiday, date: 'bad date' }, 'managedNet'), null)
  assert.equal(cotWeeklyChange(undefined, holiday, 'managedNet'), null)
  assert.equal(cotWeeklyChange({ ...prior, managedNet: null }, holiday, 'managedNet'), null)
  assert.equal(cotWeeklyChange(prior, { ...holiday, managedNet: NaN }, 'managedNet'), null)
  assert.equal(cotWeeklyChange(prior, { ...holiday, managedNet: 6 }, 'managedNet'), 0)
})

const fiveReports = ['2025-01-14', '2025-01-20', '2025-01-28', '2025-02-04', '2025-02-11']
  .map(date => ({ date, managedNet: 20 }))

test('COT matching uses the Risk Intelligence limit and carries a holiday quote through the exact boundary', () => {
  assert.equal(COT_SPOT_MAX_LAG_DAYS, riskIntel.positioning.max_price_lag_days)
  const quotes = [
    { date: '2025-01-10', value: 64 },
    { date: '2025-01-17', value: 65 },
    { date: '2025-01-20', value: null },
    { date: '2025-01-21', value: 67 },
    { date: '2025-01-28', value: 0 },
    { date: '2025-01-31', value: 69 },
    { date: '2025-02-11', value: NaN },
    { date: '2025-02-12', value: 71 }
  ]
  const matched = matchCotPrices(fiveReports, quotes)
  assert.deepEqual(matched.map(({ price, priceDate }) => [price, priceDate]), [
    [null, null], [65, '2025-01-17'], [0, '2025-01-28'], [null, null], [null, null]
  ])
})

test('COT comparison is unavailable with one quote across five reports or with no prices', () => {
  const matched = matchCotPrices(fiveReports, [{ date: fiveReports[0].date, value: 65 }])
  assert.deepEqual(matched.map(point => point.price), [65, null, null, null, null])
  assert.match(cotPriceObservation(matched), /unavailable.*endpoint/)
  assert.match(cotPriceObservation(matchCotPrices(fiveReports, [])), /unavailable.*endpoint/)
})

test('COT comparison rejects either stale endpoint and accepts equal prices from distinct fresh dates', () => {
  const fresh = [{ date: '2025-01-14', value: 65 }, { date: '2025-02-11', value: 65 }]
  const staleStart = [{ date: '2025-01-10', value: 65 }, fresh[1]]
  const staleEnd = [fresh[0], { date: '2025-02-07', value: 65 }]
  for (const quotes of [staleStart, staleEnd]) {
    assert.match(cotPriceObservation(matchCotPrices(fiveReports, quotes)), /unavailable.*endpoint/)
  }
  assert.match(cotPriceObservation(matchCotPrices(fiveReports, fresh)), /both flat/)
})
