import assert from 'node:assert/strict'
import { test } from 'node:test'
import { prepareChartRows, readRowValue } from '@savytskyi/charts/core/rows'

test('row charts preserve category spacing and repeated labels', () => {
  const rows = [{ date: 'Dec', value: 10 }, { date: 'Jan', value: null }, { date: 'Dec', value: 0 }]
  const data = prepareChartRows(rows, { kind: 'category', value: 'date' })
  assert.deepEqual(data.map(({ coordinate, label }) => [coordinate, label]), [[0, 'Dec'], [1, 'Jan'], [2, 'Dec']])
  assert.deepEqual(data.map(({ row }) => readRowValue(row, 'value')), [10, null, 0])
})

test('row charts order elapsed observations and exclude invalid coordinates', () => {
  const rows = [{ at: '2026-02-01' }, { at: 'invalid' }, { at: '2026-01-01' }]
  const data = prepareChartRows(rows, { kind: 'time', value: 'at' })
  assert.deepEqual(data.map(({ coordinate }) => coordinate), [Date.UTC(2026, 0, 1), Date.UTC(2026, 1, 1)])
  assert.deepEqual(data.map(({ index }) => index), [2, 0])
})

test('precomputed bands keep their bounds and missing values', () => {
  assert.deepEqual(readRowValue({ band: [-4, 8] }, 'band'), [-4, 8])
  assert.equal(readRowValue({ band: [null, 8] }, 'band'), null)
  assert.equal(readRowValue({ band: Infinity }, 'band'), null)
})
