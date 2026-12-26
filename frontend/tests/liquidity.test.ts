import assert from 'node:assert/strict'
import test from 'node:test'
import type { EnergyHistory, EnergySeries } from '../shared/types/energy.ts'
import { balanceGrowth, changed, netLiquidity, stressEpisodes } from '../shared/macro/liquidity.ts'

function history(code: string, frequency: EnergySeries['frequency'], unit: string, rows: [string, number | null][]): EnergyHistory {
  return { meta: { id: code, source_series_id: code, frequency, unit } as EnergySeries,
    warnings: [], points: rows.map(([date, value]) => ({ date, value })) }
}

test('net liquidity converts USD scale and requires all three observations on the same Wednesday', () => {
  const assets = history('WALCL', 'weekly', 'million USD', [['2025-01-08', 6900000], ['2025-01-15', 6800000]])
  const cash = history('WDTGAL', 'weekly', 'million USD', [['2025-01-08', 700000], ['2025-01-15', 690000]])
  const repo = history('RRPONTSYD', 'daily', 'billion USD', [['2025-01-08', 200], ['2025-01-14', 180]])
  assert.deepEqual(netLiquidity(assets, cash, repo)?.points, [
    { date: '2025-01-08', value: 6000 }, { date: '2025-01-15', value: null },
  ])
  assert.equal(netLiquidity(assets, cash, undefined), null)
})

test('balance growth uses a matched month and quantifies the USD translation contribution', () => {
  const domestic = history('XDC', 'monthly', 'billion JPY', [
    ['2024-03-01', 100], ['2025-03-01', 125], ['2025-04-01', 130],
  ])
  const usd = history('USD', 'monthly', 'billion USD', [['2024-03-01', 8], ['2025-03-01', 7]])
  assert.deepEqual(balanceGrowth(domestic, usd), { date: '2025-03-01', native: 25, usd: -12.5, fx: -37.5 })
})

test('U.S. M1 comparisons omit periods spanning the definition change', () => {
  const m1 = history('M1SL', 'monthly', 'billion USD', [
    ['2019-05-01', 20], ['2020-05-01', 50], ['2021-05-01', 75],
  ])
  assert.deepEqual(changed(m1, 12, true).points.map(point => point.value), [null, null, 50])
})

test('financial stress episodes split at a missing week and at the zero baseline', () => {
  assert.deepEqual(stressEpisodes([
    { date: '2025-01-03', value: 1 }, { date: '2025-01-10', value: 2 },
    { date: '2025-01-24', value: 3 }, { date: '2025-01-31', value: 0 }, { date: '2025-02-07', value: 1 },
  ]), [
    { start: '2025-01-24', end: '2025-01-24', peak: 3 },
    { start: '2025-01-03', end: '2025-01-10', peak: 2 },
    { start: '2025-02-07', end: '2025-02-07', peak: 1 },
  ])
})
