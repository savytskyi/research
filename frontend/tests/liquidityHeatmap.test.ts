import assert from 'node:assert/strict'
import { test } from 'node:test'
import { defaultLiquidityView, inspectLiquidity, liquidityRaster, liquidityReference, type LiquidityBook } from '@savytskyi/charts/market-depth'

test('clusters color exact adjacent levels independently by column, side and provenance', () => {
  const bid = [{ price: 81.15, quantity: 90 }, { price: 81.16, quantity: 350 }, { price: 81.17, quantity: 100 },
    { price: 81.21, quantity: 110 }]
  const ask = [{ price: 81.18, quantity: 400 }]
  const partial = [{ price: 81.14, quantity: 150 }]
  const later = [{ price: 81.18, quantity: 170 }]
  const book: LiquidityBook = { columns: [bid, ask, partial, [], later, [], [], []], tickSize: .01 }
  const original = structuredClone(book)
  const priceRow = (price: number) => Math.round((price - 81.14) * 100)
  const options = [2, 8, priceRow, (quantity: number) => quantity / 400, [0, 0, 1, 1]] as const
  const reference = liquidityReference(book)
  const raw = liquidityRaster(book, reference, { ...defaultLiquidityView, percentile: 0 }, ...options)
  const clustered = liquidityRaster(book, reference, { ...defaultLiquidityView, mode: 'cluster', percentile: 0, smoothing: 1 }, ...options)
  const cluster = clustered.clusters.get(bid[1])!
  assert.equal(cluster.total, 540)
  assert.equal(cluster.low, 81.15)
  assert.equal(cluster.high, 81.17)
  assert.equal(cluster.peak, bid[1])
  assert.ok(Math.abs(cluster.center - (81.16 + .1 / 540)) < 1e-10)
  assert.equal(clustered.clusters.size, 3)
  assert.equal(clustered.intensity[2 * (7 - 5)], 0)
  assert.equal(clustered.intensity[2 * (7 - 4) + 1], raw.intensity[2 * (7 - 4) + 1])
  assert.ok(clustered.intensity[2 * (7 - 2)] > clustered.intensity[2 * (7 - 1)])
  assert.deepEqual(book, original)
  assert.equal(inspectLiquidity(book, 0, 81.16, 2, priceRow, clustered.clusters)[0].level.quantity, 350)
})

test('fixed percentiles handle sparse outliers and can filter a later viewport', () => {
  const book: LiquidityBook = {
    columns: [[{ price: 1, quantity: 4 }, { price: 2, quantity: 8 }, { price: 3, quantity: 10 ** 9 }], [], [], []],
    tickSize: 1,
  }
  const reference = liquidityReference(book)
  assert.equal(reference[98], 8)
  const later: LiquidityBook = { ...book, columns: [[{ price: 2, quantity: 7 }, { price: 3, quantity: 20 }], [], [], []] }
  const view = liquidityRaster(later, reference, { ...defaultLiquidityView, relative: 100 },
    1, 3, price => price - 1, quantity => Math.min(1, quantity / reference[98]), [0, 1])
  assert.equal(view.threshold, 8)
  assert.equal(view.intensity[0], 1)
  assert.ok(view.intensity[1] > 0 && view.intensity[1] < .12)
})
