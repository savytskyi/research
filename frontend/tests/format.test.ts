import assert from 'node:assert/strict'
import { test } from 'node:test'
import { changeUnit, formatOrdinal, formatValue, ordinal, ordinalPercentile, percentileTick } from '../shared/lib/format.ts'

test('a change in a percentage level is shown in percentage points', () => {
  assert.equal(changeUnit('%'), 'pp')
  assert.equal(changeUnit('MBBL'), 'MBBL')
  assert.equal(formatValue(-1.2, changeUnit('%'), true), '-1.20 pp')  // utilization 91.4% -> 90.2%
  assert.equal(formatValue(0.5, changeUnit('%'), true), '+0.50 pp')
  assert.equal(formatValue(90.2, '%'), '90.20%')
})

test('percentile axis ticks are rounded so raw domain ends fit the axis', () => {
  assert.equal(percentileTick(96.15384615384616), '96.2%')
  assert.equal(percentileTick(69.23076923076923), '69.2%')
  assert.equal(percentileTick(50), '50%')
  assert.equal(percentileTick(0), '0%')
  assert.equal(percentileTick(Number.NaN), '')
})

test('ordinal and percentile formatting use proper English ordinal suffixes', () => {
  assert.equal(ordinal(1), '1st')
  assert.equal(ordinal(2), '2nd')
  assert.equal(ordinal(3), '3rd')
  assert.equal(ordinal(4), '4th')
  assert.equal(ordinal(11), '11th')
  assert.equal(ordinal(12), '12th')
  assert.equal(ordinal(13), '13th')
  assert.equal(ordinal(21), '21st')
  assert.equal(ordinal(22), '22nd')
  assert.equal(ordinal(23), '23rd')
  assert.equal(formatValue(1, 'percentile'), '1st %ile')
  assert.equal(formatValue(22, 'percentile'), '22nd %ile')
  assert.equal(ordinalPercentile(Number.NaN), 'No data')
  assert.equal(ordinalPercentile(93), '93rd percentile')
  assert.equal(formatOrdinal(null), '—')
  assert.equal(formatOrdinal(undefined, 'n/a'), 'n/a')
  assert.equal(formatOrdinal(23), '23rd')
})
