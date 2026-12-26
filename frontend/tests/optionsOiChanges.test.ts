import assert from 'node:assert/strict'
import test from 'node:test'
import { OPTIONS_ANALYTICS_ENDPOINTS, optionsParameters } from '../server/options/optionsAnalytics.ts'
import { fmtOiGex, fmtOiPct, gammaChangeBars, oiCompareParam, oiStrikeBars } from '../src/lib/optionsGamma.ts'

test('gamma-oi-changes is routed and its filters pass the parameter whitelist', () => {
  assert.ok((OPTIONS_ANALYTICS_ENDPOINTS as readonly string[]).includes('gamma-oi-changes'))
  assert.deepEqual(optionsParameters(new URLSearchParams('future=CLZ6&side=puts&limit=15&compare=previous&expiry=20261117&class=LO&unit=futures_1usd&sort=gamma')),
    { future: 'CLZ6', side: 'puts', limit: '15', compare: 'previous', expiry: '20261117', class: 'LO', unit: 'futures_1usd', sort: 'gamma' })
})

test('gamma-oi-coverage is routed and its days parameter passes the whitelist', () => {
  assert.ok((OPTIONS_ANALYTICS_ENDPOINTS as readonly string[]).includes('gamma-oi-coverage'))
  assert.deepEqual(optionsParameters(new URLSearchParams('future=CLZ6&days=10&as_of=2026-11-05T20:00:00Z')),
    { future: 'CLZ6', days: '10', as_of: '2026-11-05T20:00:00Z' })
})

test('the dashboard comparison maps to one compare value; custom needs a date', () => {
  assert.equal(oiCompareParam('previous', ''), 'previous')
  assert.equal(oiCompareParam('prior', '2026-11-01'), 'prior')
  assert.equal(oiCompareParam('custom', '2026-11-01'), '2026-11-01')
  assert.equal(oiCompareParam('custom', ''), null)
})

test('strike bars keep each side on its own half and split the net change by direction', () => {
  const rows = [{ strike: 90, call_net: 60, put_net: -180 }, { strike: 100, call_net: 0, put_net: null }]
  const [a, b] = oiStrikeBars(rows, 'all')
  // magnitudes only: the chart mirrors puts below zero, the signed net stays for the tooltip
  assert.deepEqual([a.call_up, a.call_down, a.put_up, a.put_down, a.call_net, a.put_net], [60, 0, 0, 180, 60, -180])
  assert.deepEqual([b.call_up, b.call_down, b.put_up, b.put_down], [0, 0, null, null])  // no put contract: no bar, not zero
  const calls = oiStrikeBars(rows, 'calls')[0]
  assert.deepEqual([calls.put_up, calls.put_down, calls.put_net], [null, null, null])
  const puts = oiStrikeBars(rows, 'puts')[0]
  assert.deepEqual([puts.call_up, puts.call_down, puts.put_down], [null, null, 180])
})

test('percentage change from zero has no percentage', () => {
  assert.equal(fmtOiPct(null, 'from_zero'), 'new from 0')
  assert.equal(fmtOiPct(-40.75, null), '-40.8%')
  assert.equal(fmtOiPct(60, null), '+60.0%')
  assert.equal(fmtOiPct(null, null), '—')
})

test('gamma change bars keep the real sign per side and show the signed proxy only with both sides', () => {
  const rows = [{ strike: 90, call_gex_change: 60, put_gex_change: -180, signed_gex_change: 240 },
    { strike: 100, call_gex_change: null, put_gex_change: 5, signed_gex_change: -5 }]
  assert.deepEqual(gammaChangeBars(rows, 'all')[0], { strike: 90, call_change: 60, put_change: -180, signed_change: 240 })
  assert.deepEqual(gammaChangeBars(rows, 'all')[1].call_change, null)  // no comparable call: no bar, not zero
  assert.deepEqual(gammaChangeBars(rows, 'calls')[0], { strike: 90, call_change: 60, put_change: null, signed_change: null })
  assert.deepEqual(gammaChangeBars(rows, 'puts')[0], { strike: 90, call_change: null, put_change: -180, signed_change: null })
})

test('gamma exposure formats per unit', () => {
  assert.equal(fmtOiGex(2.25, 'futures_1usd', true), '+2.3 fut')
  assert.equal(fmtOiGex(-1234.4, 'futures_1usd', true), '-1,234 fut')
  assert.match(fmtOiGex(1_500_000, 'usd_1pct'), /\/1%$/)
  assert.equal(fmtOiGex(null, 'usd_1pct'), '—')
})
