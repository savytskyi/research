import { strict as assert } from 'node:assert'
import { test } from 'node:test'
import { expirationStrategy, expectedRange, quoteMid } from '../src/lib/optionsTrading.ts'
import type { OptionsChainRow } from '../shared/types/optionsAnalytics.ts'

const row = (strike: number, right: 'C' | 'P', bid: number | null, ask: number | null, multiplier = 1000) =>
  ({ strike, right, bid, ask, multiplier, delta: right === 'P' ? -0.25 : 0.25, gamma: 0.03, theta: -0.05, vega: 0.02 }) as OptionsChainRow

test('short put includes the negative futures tail and scales cash Greeks once', () => {
  const put = row(70, 'P', 2, 2.2)
  const result = expirationStrategy([{ option: put, side: -1 }], 2, 'sides')!
  assert.equal(result.best, 4000)
  assert.equal(result.worst, -Infinity)
  assert.deepEqual(result.breaks, [68])
  assert.equal(result.payoff(-10), -156_000)
  assert.deepEqual(result.greeks, { delta: 500, gamma: -60, theta: 100, vega: -40 })
})

test('put and call verticals have bounded risk and use each captured side', () => {
  const put = expirationStrategy([
    { option: row(70, 'P', 2, 2.5, 100), side: -1 },
    { option: row(65, 'P', 0.5, 0.75, 100), side: 1 }
  ], 1, 'sides')!
  assert.equal(put.best, 125)
  assert.equal(put.worst, -375)
  assert.deepEqual(put.breaks, [68.75])
  const call = expirationStrategy([
    { option: row(30, 'C', 0.5, 0.7, 5000), side: -1 },
    { option: row(31, 'C', 0.1, 0.25, 5000), side: 1 }
  ], 1, 'sides')!
  assert.equal(call.best, 1250)
  assert.equal(call.worst, -3750)
  assert.deepEqual(call.breaks, [30.25])
})

test('protective option limits the futures position loss and preserves missing Greeks', () => {
  const put = { ...row(65, 'P', 1, 2), vega: null }
  const result = expirationStrategy([{ option: put, side: 1 }], 1, 'sides',
    { entry: 70, side: 1, multiplier: 1000 })!
  assert.equal(result.best, Infinity)
  assert.equal(result.worst, -7000)
  assert.deepEqual(result.breaks, [72])
  assert.equal(result.greeks.delta, 750)
  assert.equal(result.greeks.vega, null)
})

test('incomplete and crossed quotes, missing multipliers and invalid horizons remain unavailable', () => {
  const sell = row(70, 'P', 0, 3)
  assert.equal(expirationStrategy([{ option: sell, side: -1 }], 1, 'sides'), null)
  assert.equal(expirationStrategy([{ option: sell, side: -1 }], 1, 'mid')?.premium, 1500)
  assert.equal(quoteMid(row(70, 'P', null, 2)), null)
  assert.equal(quoteMid(row(70, 'P', 3, 2)), null)
  assert.equal(quoteMid({ ...sell, status: 'failed' }), null)
  assert.equal(expirationStrategy([{ option: { ...sell, multiplier: null }, side: 1 }], 1, 'mid'), null)
  assert.deepEqual(expectedRange(100, 0.2, 365), [80, 120])
  assert.equal(expectedRange(-5, 0.2, 30), null)
  assert.equal(expectedRange(100, null, 30), null)
})

test('CBOT cash payoff and monetary Greeks use USD per quoted cent', () => {
  const put = { ...row(452, 'P', 4.5, 5, 5000), price_magnifier: 100, currency: 'USD',
    gamma: 0.0319, theta: -0.18, vega: 0.35 }
  const future = { entry: 455, side: 1 as const, multiplier: 5000, price_magnifier: 100, currency: 'USD' }
  const result = expirationStrategy([{ option: put, side: 1 }], 2, 'sides', future)!
  assert.equal(result.pointValue, 50)
  assert.equal(result.premium, -500)
  assert.equal(result.payoff(400), -800)
  assert.deepEqual(result.breaks, [460])
  assert.equal(result.greeks.delta / 5000, 1.5)
  assert.equal(result.greeks.theta, -18)
  assert.equal(result.greeks.vega, 35)
  assert.equal(expirationStrategy([{ option: put, side: 1 }], 2, 'sides', { ...future, price_magnifier: 1 }), null)
  assert.equal(expirationStrategy([{ option: put, side: 1 }], 2, 'sides', { ...future, currency: 'EUR' }), null)
})
