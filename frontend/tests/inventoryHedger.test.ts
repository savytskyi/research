import assert from 'node:assert/strict'
import { test } from 'node:test'
import { InventoryHedgerApiError, loadInventoryHedger } from '../server/options/inventoryHedger.ts'
import { checksPassed, curveRows, describeTest, pctFmt, pFmt, regimeSpans, seriesRows, signed, testsFor } from '../src/lib/inventoryHedger.ts'
import type { InventoryHedger, Test, WeeklySeries } from '../src/types/inventoryHedger.ts'

const mk = (id: string, status: Test['status'], p: number, outcome: Test['outcome'] = 'sp13', h = 20): Test => ({
  id, model: [id.split('.')[0]], outcome, h, status, q_insample: 0.9, q_oos: 0.9,
  checks: { insample_fdr: false, controls: true, oos_cw: status !== 'not_supported' },
  insample: { n: 900, n_indep: 225, first: '2009-04-17', last: '2026-09-04', coefs: [-0.0123], t: [-2.1], p, p_hac: p, p_nonoverlap: p,
    r2: 0.01, ic: -0.05, effect: -0.0123, feature_sd: [10], y_mean: 0, y_sd: 0.02, eras: {}, ex_crisis: null, regimes: {} }
})
const data = {
  settings: { features: { cush_sa: 'Cushing stocks vs 5-year seasonal norm (%)', s13: 'CL1-CL3 spread' }, horizon_labels: { '20': '4w' },
    outcome_labels: { sp13: 'CL1-CL3 spread (long front)', cl: 'CL outright', sp12: 'CL1-CL2' } },
  tests: [
    mk(
      's13.sp13@20',
      'not_supported',
      0.4
    ),
    mk(
      'cush_sa.sp13@20',
      'fragile',
      0.2
    ),
    mk(
      's13.cl@20',
      'fragile',
      0.01,
      'cl'
    ),
    mk(
      'crude_sa.sp13@20',
      'not_supported',
      0.05
    )
  ]
} as unknown as InventoryHedger

const series = {
  date: ['2020-01-03', '2020-01-10', '2020-01-17', '2020-01-24', '2020-01-31'],
  regime: ['tight', 'tight', null, 'excess', 'excess'],
  s13: [1, 2, 3, 4, 5], crude_sa: [0.5, null, 1, 1, 1]
} as unknown as WeeklySeries

test('formats signed percentages and p-values', () => {
  assert.equal(pctFmt(0.0123), '+1.23%')
  assert.equal(pctFmt(-0.5, 0), '-50%')
  assert.equal(pctFmt(null), '–')
  assert.equal(signed(2.345, 1, '%'), '+2.3%')
  assert.equal(pFmt(0.0004), '<0.001')
  assert.equal(pFmt(0.0456), '0.046')
})

test('orders tests of one outcome and horizon by status, then p', () => {
  assert.deepEqual(testsFor(data, 'sp13', 20).map(t => t.id), ['cush_sa.sp13@20', 'crude_sa.sp13@20', 's13.sp13@20'])
  assert.deepEqual(testsFor(data, 'cl', 20).map(t => t.id), ['s13.cl@20'])
  assert.equal(checksPassed(data.tests[1]), 2)
})

test('describes a test in words with its sample', () => {
  const s = describeTest(data, data.tests[1])
  assert.match(s, /lower CL1-CL3 spread \(long front\) returns over 4w/)
  assert.match(s, /n 900, ~225 independent windows, 2009–2026/)
})

test('builds chart rows and contiguous regime spans', () => {
  assert.deepEqual(seriesRows(series, ['s13', 'crude_sa'], '2020-01-10').map(r => [r.date, r.s13, r.crude_sa]),
    [['2020-01-10', 2, null], ['2020-01-17', 3, 1], ['2020-01-24', 4, 1], ['2020-01-31', 5, 1]])
  assert.equal(seriesRows(series, ['s13'], null, 2).at(-1)!.date, '2020-01-31')
  assert.deepEqual(regimeSpans(seriesRows(series, ['regime'], null)), [
    { from: '2020-01-03', to: '2020-01-10', regime: 'tight' }, { from: '2020-01-24', to: '2020-01-31', regime: 'excess' }])
  assert.deepEqual(curveRows({ test: 'x', days: ['2020-01-03'], net: [0.0125] }), [{ date: '2020-01-03', net: 1.25 }])
})

test('server validates parameters, unwraps envelopes and caches by input stamps', async () => {
  const calls: string[][] = []
  const run = async (args: string[]) => {
    calls.push(args)
    return JSON.stringify({ ok: true, data: { n: calls.length } })
  }
  const root = '/nonexistent-root'
  await assert.rejects(loadInventoryHedger(root, 'study', new URLSearchParams('x=1'), run), InventoryHedgerApiError)
  await assert.rejects(loadInventoryHedger(root, 'curve', new URLSearchParams('test=../etc'), run), /valid test id/)
  assert.deepEqual(await loadInventoryHedger(root, 'study', new URLSearchParams(), run), { n: 1 })
  assert.deepEqual(await loadInventoryHedger(root, 'study', new URLSearchParams(), run), { n: 1 })
  await assert.rejects(loadInventoryHedger(root, 'curve', new URLSearchParams('test=scarcity+hedge.sp13@20'), run), /valid test id/)
  const encoded = `test=${encodeURIComponent('scarcity+hedge.sp13@20')}`
  assert.deepEqual(await loadInventoryHedger(root, 'curve', new URLSearchParams(encoded), run), { n: 2 })
  assert.deepEqual(calls[1], ['-m', 'backend.analytics.inventory_hedger.api', 'curve', JSON.stringify({ test: 'scarcity+hedge.sp13@20' })])
  const failing = async () => JSON.stringify({ ok: false, status: 503, error: 'not built' })
  await assert.rejects(loadInventoryHedger('/other-root', 'curve', new URLSearchParams('test=s13.cl@5'), failing),
    (e: unknown) => e instanceof InventoryHedgerApiError && e.status === 503)
})
