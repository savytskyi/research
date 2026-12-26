import { marketColor } from '@savytskyi/charts/engine/render/matrix-colors'
import test from 'node:test'
import assert from 'node:assert/strict'
import {
  fmtGreek, fmtUsd, contractCode, freshnessNotices, defaultExpiry, fmtHeatmapValue, fmtIv, fmtIvChange, futureLabel, inStrikeWindow, largestBy, NO_SNAPSHOT,
  optionsUrl, resolutionSummary, smileLines, sortRows
} from '../src/lib/optionsFlow.ts'
import type { OptionsExpiry, OptionsFreshness, OptionsFuture, OptionsSmileResponse, OptionsSnapshot } from '../shared/types/optionsAnalytics.ts'

const future = (position: number | null, month: string, local: string) => ({
  con_id: 1, symbol: 'CL', local_symbol: local, contract_month: month, last_trade_date: '', multiplier: 1000, trading_class: 'CL',
  expiries: 1, expiries_with_data: 1, latest_captured_at: null, expired: position == null, tracked: true, position, position_label: ''
}) satisfies OptionsFuture

const expiry = (expiry: string, monthly: boolean, snapshots: number, expired = false) => ({
  expiry_id: 1, trading_class: monthly ? 'LO' : 'WL2', expiry, exchange: 'NYMEX', multiplier: 1000, declared_strike_count: null,
  contracts: 10, snapshots, dte: 3, expired, monthly, latest_snapshot: null
}) satisfies OptionsExpiry

const snapshot = (trading_date: string): OptionsSnapshot => ({
  run_id: 1, expiry_id: 1, trading_date, captured_at: `${trading_date}T20:00:00.000Z`, future_price: 95, contracts: 4,
  with_data: 4, with_oi: 4, with_volume: 4, with_iv: 4, with_gamma: 3, completeness: { data: 1, oi: 1, volume: 1, iv: 1, gamma: 0.75 }
})

test('futures are labelled by position and two-digit contract code', () => {
  assert.equal(contractCode(future(1, '202611', 'CLX6')), 'CLX26')
  assert.equal(futureLabel(future(1, '202611', 'CLX6')), 'Front · CLX26')
  assert.equal(futureLabel(future(2, '202612', 'CLZ6')), '2nd · CLZ26')
  assert.equal(futureLabel(future(3, '202701', 'CLF7')), '3rd · CLF27')
  assert.equal(futureLabel(future(null, '202610', 'CLV6')), 'Expired · CLV26')
  assert.equal(contractCode({ symbol: 'CL', local_symbol: 'CLX6', contract_month: null }), 'CLX6')
})

test('default expiry prefers the monthly with data, then the nearest with data', () => {
  assert.equal(defaultExpiry([expiry('20261012', false, 1), expiry('20261015', true, 2)])?.expiry, '20261015')
  assert.equal(defaultExpiry([expiry('20261012', false, 1), expiry('20261015', true, 0)])?.expiry, '20261012')
  assert.equal(defaultExpiry([expiry('20261009', true, 3, true), expiry('20261115', true, 0)])?.expiry, '20261115')
  const today = { ...expiry('20261012', false, 1), dte: 0 }
  assert.equal(defaultExpiry([today, expiry('20261013', false, 1), expiry('20261015', true, 0)])?.expiry, '20261013')
  assert.equal(defaultExpiry([today, expiry('20261015', true, 0)])?.expiry, '20261012')
  assert.equal(defaultExpiry([]), null)
})

test('request URLs are stable and skip empty parameters', () => {
  assert.equal(optionsUrl('oi', { future: 'CLX6', compare: '1w', as_of: null, expiry: '20261117', class: '' }),
    '/api/options/oi?compare=1w&expiry=20261117&future=CLX6')
  assert.equal(optionsUrl('futures', {}), '/api/options/futures')
})

test('a missing comparison says so instead of resolving silently', () => {
  const missing = resolutionSummary({
    status: 'no_data',
    snapshot: null,
    requested_date: '2026-09-12',
    requested_at: null,
    reason: 'no completed snapshot at or before the requested date'
  })
  assert.equal(missing.ok, false)
  assert.equal(missing.text, NO_SNAPSHOT)
  assert.match(missing.detail!, /requested 2026-09-12/)
  assert.equal(resolutionSummary(null).text, NO_SNAPSHOT)
  const shifted = resolutionSummary({ status: 'ok', snapshot: snapshot('2026-10-02'), requested_date: '2026-10-05', requested_at: null, reason: null })
  assert.equal(shifted.ok, true)
  assert.match(shifted.detail!, /requested 2026-10-05/)
})

const smile = {
  status: 'ok', expiry: {} as never, warnings: [], mode: 'otm', x_mode: 'strike', x_label: 'Strike', atm_band: 0.01,
  series: [
    { key: 'current', label: 'Current', status: 'ok', requested_date: null, requested_at: 'latest', reason: null, snapshot: snapshot('2026-10-12'),
      duplicate_of: null, future_price: 95, atm_iv: 0.45, curves: { otm: [
        { x: 90, strike: 90, moneyness_pct: -5.26, iv: 0.52, quoted: true, source_right: 'P' },
        { x: 100, strike: 100, moneyness_pct: 5.26, iv: 0.47, quoted: false, source_right: 'C' }] } },
    {
      key: '1w',
      label: '1W',
      status: 'ok',
      requested_date: '2026-10-05',
      requested_at: null,
      reason: null,
      snapshot: snapshot('2026-10-05'),
      duplicate_of: null,
      future_price: 94,
      atm_iv: 0.4,
      curves: { otm: [{
          x: 90,
          strike: 90,
          moneyness_pct: -4.26,
          iv: 0.5,
          quoted: true,
          source_right: 'P'
        }] }
    },
    { key: '1m', label: '1M', status: 'no_data', requested_date: '2026-09-12', requested_at: null, reason: 'none', snapshot: null,
      duplicate_of: null, future_price: null, atm_iv: null, curves: { otm: [] } }
  ]
} satisfies OptionsSmileResponse

test('smile lines switch axis client-side and drop hidden or missing series', () => {
  const all = new Set(['current', '1w', '1m'])
  const byStrike = smileLines(smile, 'otm', 'strike', all)
  assert.deepEqual(byStrike.map(line => line.seriesKey), ['current', '1w'])
  assert.deepEqual(byStrike[0].points.map(p => [p.px, p.py, p.right]), [[90, 52, 'P'], [100, 47, 'C']])
  const byMoneyness = smileLines(smile, 'otm', 'moneyness', all)
  assert.deepEqual(byMoneyness[1].points.map(p => p.px), [-4.26])
  assert.equal(byMoneyness[1].points[0].tradingDate, '2026-10-05')
  assert.deepEqual(smileLines(smile, 'otm', 'strike', new Set(['1w'])).map(line => line.seriesKey), ['1w'])
  assert.deepEqual(smileLines(null, 'otm', 'strike', all), [])
})

test('sorting keeps missing values last in both directions', () => {
  const rows = [{ strike: 90, v: 3 }, { strike: 95, v: null }, { strike: 100, v: -1 }]
  assert.deepEqual(sortRows(rows, 'v', 'desc').map(r => r.strike), [90, 100, 95])
  assert.deepEqual(sortRows(rows, 'v', 'asc').map(r => r.strike), [100, 90, 95])
  assert.equal(largestBy(rows, 'v')?.strike, 90)
  assert.equal(largestBy([{ v: null }], 'v'), null)
})

test('strike window filters around F and keeps everything without F', () => {
  const rows = [80, 90, 95, 100, 120].map(strike => ({ strike }))
  assert.deepEqual(inStrikeWindow(rows, 95, '10').map(r => r.strike), [90, 95, 100])
  assert.equal(inStrikeWindow(rows, null, '10').length, 5)
  assert.equal(inStrikeWindow(rows, 95, 'all').length, 5)
})

test('heatmap cells: missing stays missing, diverging is symmetric', () => {
  assert.equal(marketColor(0, { min: -10, max: 5 }, true), 'rgba(148,163,184,0.22)')
  assert.match(marketColor(-10, { min: -10, max: 5 }, true)!, /^rgba\(244,114,182,1\.000\)$/)
  assert.match(marketColor(5, { min: -10, max: 5 }, true)!, /^rgba\(76,201,240,0\.575\)$/)
  assert.equal(fmtHeatmapValue(null, 'oi', 'contracts'), 'No data')
  assert.equal(fmtHeatmapValue(0.455, 'iv', 'decimal'), '45.50%')
  assert.equal(fmtHeatmapValue(0.012, 'iv_change', 'decimal'), '+1.20 vp')
  assert.equal(fmtHeatmapValue(-1200000, 'signed_gex_proxy', 'usd_per_1pct'), '−$1.2M per 1%')
})

test('IV formatting uses decimals from the API', () => {
  assert.equal(fmtIv(0.4551), '45.5%')
  assert.equal(fmtIv(null), '—')
  assert.equal(fmtIvChange(-0.005), '-0.50 vp')
})

test('tiny greeks and dollar values are not rounded to zero', () => {
  assert.equal(fmtGreek(-0.0000123), '-1.23e-5')
  assert.equal(fmtGreek(0.07733), '0.0773')
  assert.equal(fmtGreek(0), '0')
  assert.equal(fmtUsd(0.3), '<$1')
  assert.equal(fmtUsd(-0.3), '−<$1')
  assert.equal(fmtUsd(0), '$0')
})

const freshness = (over: Partial<OptionsFreshness> = {}): OptionsFreshness => ({
  latest_captured_at: '2026-10-13T12:00:00.000Z', latest_trading_date: '2026-10-13', age_hours: 2, expected_window: null,
  stale: false, replay: false, snapshots: 5, history: true, last_attempt: null, last_success: null, ...over
})

test('freshness: fresh data with an available comparison says nothing', () => {
  assert.deepEqual(freshnessNotices(freshness(), { status: 'ok' }, 'Prior snapshot'), [])
  assert.deepEqual(freshnessNotices(null, { status: 'no_data' }, 'Prior snapshot'), [])
})

test('freshness: stale data and a later failed sync are warnings', () => {
  const notices = freshnessNotices(freshness({
    stale: true,
    age_hours: 50,
    expected_window: {
      name: 'post_settlement',
      start: '2026-10-14T18:45:00.000Z',
      end: '2026-10-14T20:45:00.000Z'
    },
    last_attempt: {
      status: 'failed',
      started_at: '2026-10-14T12:00:00.000Z',
      finished_at: null,
      run_id: null,
      trading_date: null,
      as_of: null,
      error: 'GatewayError: Cannot connect',
      window: 'morning'
    }
  }), { status: 'ok' }, 'Previous day')
  assert.equal(notices.length, 2)
  assert.ok(notices.every(n => n.tone === 'warning'))
  assert.match(notices[0].text, /Stale data.*2\.1 days old; the post-settlement snapshot due 2026-10-14 18:45 UTC is missing/)
  assert.match(notices[1].text, /Cannot connect/)
})

test('freshness: replay is not stale; a failed sync before the latest snapshot is not reported', () => {
  const notices = freshnessNotices(freshness({
    stale: true,
    replay: true,
    last_attempt: {
      status: 'failed',
      started_at: '2026-10-13T08:00:00.000Z',
      finished_at: null,
      run_id: 4,
      trading_date: null,
      as_of: null,
      error: 'x',
      window: null
    }
  }), { status: 'ok' }, 'Previous day')
  assert.deepEqual(notices.map(n => n.tone), ['info'])
  assert.match(notices[0].text, /Replaying/)
})

test('freshness: unavailable comparison distinguishes no history from a missing period', () => {
  const single = freshnessNotices(freshness({ snapshots: 1, history: false }), { status: 'no_data' }, 'Prior snapshot')
  assert.match(single[0].text, /Only 1 snapshot of this expiry so far/)
  const missing = freshnessNotices(freshness(), { status: 'no_data' }, '1M')
  assert.match(missing[0].text, /No 1M snapshot exists/)
})
