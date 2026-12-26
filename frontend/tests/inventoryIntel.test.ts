import assert from 'node:assert/strict'
import { test } from 'node:test'
import { InventoryApiError, inventoryParameters, loadInventoryIntel } from '../server/research/inventoryIntel.ts'
import { withInventoryIntel } from '../server/research/marketPulse.ts'
import { asOfFromSearch, chartRows, directionTone, formatMb, formatStock, ordinal, signedZ, windowFromSearch } from '../src/lib/inventoryIntel.ts'
import type { InventorySignals } from '../shared/types/inventoryIntel.ts'
import type { PulseFactor } from '../shared/types/marketPulse.ts'

test('formats stocks in million barrels and keeps other units', () => {
  assert.equal(formatStock(412517, 'kb'), '412.5 mb')
  assert.equal(formatStock(-3060, 'kb', true), '−3.1 mb')
  assert.equal(formatStock(2683.2, 'million bbl'), '2,683 mb')
  assert.equal(formatStock(-0.1, '%', true), '−0.1 pp')
  assert.equal(formatStock(null, 'kb'), '—')
  assert.equal(formatMb(-3.06), '−3.06')
  assert.equal(ordinal(84), '84th')
  assert.equal(ordinal(1), '1st')
  assert.equal(ordinal(12), '12th')
  assert.equal(signedZ(-1.14), '−1.1σ')
})

test('window and as-of parameters are validated in the browser', () => {
  assert.equal(windowFromSearch('10'), 10)
  assert.equal(windowFromSearch('7'), 5)
  assert.equal(asOfFromSearch('2025-06-10', new Date('2026-10-25')), '2025-06-10')
  assert.equal(asOfFromSearch('2027-01-01', new Date('2026-10-25')), null)
  assert.equal(asOfFromSearch('junk'), null)
})

test('chart rows never draw a partial band', () => {
  const rows = chartRows([
    {
      slot: '2026-10-16',
      label: 'Oct 16',
      week: 42,
      current: 1,
      current_period: '2026-10-16',
      previous_year: 2,
      n: 10,
      mean: 3,
      min: 1,
      max: 5,
      p10: 1.5,
      p25: 2,
      p50: 3,
      p75: 4,
      p90: 4.5
    },
    { slot: '2026-10-23', label: 'Oct 23', week: 43, current: null, current_period: null, previous_year: 2, n: 9 }
  ], true)
  assert.deepEqual(rows[0].outer, [1.5, 4.5])
  assert.equal(rows[1].range, null)
  assert.equal(chartRows(rows, false)[0].inner, null)
})

test('tightening is green, loosening red, unknown muted', () => {
  assert.equal(directionTone('tightening'), 'positive')
  assert.equal(directionTone('loosening'), 'negative')
  assert.equal(directionTone('mixed'), 'warning')
  assert.equal(directionTone('unknown'), 'muted')
})

test('server rejects unknown, repeated and oversized parameters', () => {
  assert.throws(() => inventoryParameters(new URLSearchParams('foo=1')), InventoryApiError)
  assert.throws(() => inventoryParameters(new URLSearchParams('window=5&window=10')), InventoryApiError)
  assert.throws(() => inventoryParameters(new URLSearchParams(`metric=${'x'.repeat(41)}`)), InventoryApiError)
  assert.deepEqual(inventoryParameters(new URLSearchParams('window=10&as_of=2025-06-10')), { window: '10', as_of: '2025-06-10' })
})

test('server relays the Python envelope and its error status', async () => {
  const calls: string[][] = []
  const ok = await loadInventoryIntel(
    '/nonexistent',
    'formulas',
    new URLSearchParams(),
    async args => {
      calls.push(args)
      return JSON.stringify({
        ok: true,
        data: { a: 1 }
      })
    }
  )
  assert.deepEqual(ok, { a: 1 })
  assert.deepEqual(calls[0].slice(0, 3), ['-m', 'backend.analytics.inventory_intel.api', 'formulas'])
  await assert.rejects(loadInventoryIntel('/nonexistent', 'seasonal', new URLSearchParams('metric=x'),
    async () => JSON.stringify({ ok: false, status: 404, error: 'unknown metric: x' })), (e: unknown) => e instanceof InventoryApiError && e.status === 404)
  await assert.rejects(loadInventoryIntel('/nonexistent', 'nope', new URLSearchParams()), (e: unknown) => e instanceof InventoryApiError && e.status === 404)
})

test('Global Stocks revalidates the STEO files for repeated requests', async () => {
  const cutoff = new URLSearchParams('as_of=2025-12-15&provenance=strict')
  let reads = 0
  const run = async (args: string[]) => {
    assert.deepEqual(args, ['-m', 'backend.analytics.inventory_intel.api', 'global_stocks',
      '{"as_of":"2025-12-15","provenance":"strict"}'])
    return JSON.stringify({ ok: true, data: { reads: ++reads } })
  }
  assert.deepEqual(await loadInventoryIntel('/nonexistent', 'global_stocks', cutoff, run), { reads: 1 })
  assert.deepEqual(await loadInventoryIntel('/nonexistent', 'global_stocks', cutoff, run), { reads: 2 })
})

const factor = (reading: PulseFactor['reading']): PulseFactor => ({
  key: 'inventories', label: 'Inventories', reading, state: 'drawing', summary: 'Assessment: bullish.', confidence: 'medium',
  counts: { bullish: 1, bearish: 0, neutral: 0 }, evidence: [], warnings: []
})
const intel = (outcome: InventorySignals['outcome']): InventorySignals => ({
  as_of: '2026-10-25T00:00:00Z', latest_weekly_period: '2026-10-16', outcome, explanation: '', weights: { tightening: 4.5, loosening: 1.9 },
  counts: { tightening: 6, loosening: 3, neutral: 4, unknown: 1 }, caveat: '', link: '/inventories', signals: [], notes: [], metrics: []
})

test('Market Pulse annotates the inventories factor and flags disagreement', () => {
  const agree = withInventoryIntel(factor('bullish'), intel('tightening'), null)
  assert.equal(agree.reading, 'bullish')  // never replaces the assessment reading
  assert.match(agree.summary, /Inventory Intelligence \(week ending 2026-10-16\): tightening \(4\.5:1\.9/)
  assert.equal(agree.evidence.at(-1)?.link, '/inventories')
  assert.equal(agree.warnings.length, 0)
  assert.match(withInventoryIntel(factor('bullish'), intel('loosening'), null).warnings[0], /against the assessment/)
  assert.match(withInventoryIntel(factor('bullish'), null, 'boom').warnings[0], /unavailable: boom/)
  assert.deepEqual(withInventoryIntel(factor('bullish'), null, null), factor('bullish'))
})
