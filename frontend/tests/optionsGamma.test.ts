import test from 'node:test'
import assert from 'node:assert/strict'
import {
  changeRows, compareParam, comparisonKey, coverageState, displayContract, fmtCoverage, fmtGex, focusContract, gammaExpiryKey, gammaViewKey,
  historyParams, mergeProfiles, segmentByContract, mergeStrikeRows, optionExpiryLabel, parseGammaExpiry, parseGammaView, rankedLabel, rankShort,
  topMovers, wallRows
} from '../src/lib/optionsGamma.ts'
import type { GammaCompareSeries, GammaProfilePoint, GammaSeriesPoint, GammaStrikeRow } from '../shared/types/optionsGamma.ts'

const months = new Map<string, string | null>([['CLX6', '202611'], ['CLZ6', '202612'], ['CLF7', '202701']])

test('view selection round-trips through the URL form and rejects junk', () => {
  for (const view of [{ kind: 'aggregate' }, { kind: 'rank', rank: 2 }, { kind: 'contract', contract: 'CLZ6' }] as const) {
    assert.deepEqual(parseGammaView(gammaViewKey(view)), view)
  }
  assert.deepEqual(parseGammaView('r99'), { kind: 'aggregate' })
  assert.deepEqual(parseGammaView('c:CL Z6'), { kind: 'aggregate' })
  assert.deepEqual(parseGammaView(null), { kind: 'aggregate' })
})

test('option expiry selection keeps the trading class', () => {
  assert.deepEqual(parseGammaExpiry('20261117:LO'), { expiry: '20261117', tradingClass: 'LO' })
  assert.equal(parseGammaExpiry('all'), null)
  assert.equal(gammaExpiryKey(parseGammaExpiry('20261113:LO2')), '20261113:LO2')
  assert.equal(optionExpiryLabel({ option_expiry: '20261113', trading_class: 'LO2', expiry_kind: 'weekly_friday' }), '2026-11-13 · LO2 Fri weekly')
})

test('actual futures symbols are shown with a two-digit year, never hidden behind a rank', () => {
  assert.equal(displayContract('CLZ6', months), 'CLZ26')
  assert.equal(displayContract('CLF7', months), 'CLF27')
  assert.equal(displayContract('CLH7', months), 'CLH7') // month unknown: IBKR symbol unchanged
  assert.equal(rankedLabel(1, 'CLX6', months), 'Front · CLX26')
  assert.equal(rankedLabel(3, 'CLF7', months), '3rd · CLF27')
  assert.deepEqual([1, 2, 3, 4, 11, 12, 13, 21, null].map(rankShort), ['Front', '2nd', '3rd', '4th', '11th', '12th', '13th', '21st', 'Expired'])
})

test('strike panels use the selected contract, the contract at the rank, or the nearest-ranked contract with data', () => {
  const rows = [
    { contract: 'CLX6', contract_rank: 1, status: 'no_data' as const },
    { contract: 'CLZ6', contract_rank: 2, status: 'ok' as const },
    { contract: 'CLF7', contract_rank: 3, status: 'ok' as const }
  ]
  assert.equal(focusContract({ kind: 'aggregate' }, rows), 'CLZ6')
  assert.equal(focusContract({ kind: 'rank', rank: 3 }, rows), 'CLF7')
  assert.equal(focusContract({ kind: 'rank', rank: 6 }, rows), null)
  assert.equal(focusContract({ kind: 'contract', contract: 'CLG7' }, rows), 'CLG7')
})

test('comparison parameters request every preset in one call; custom is keyed `custom`', () => {
  assert.equal(compareParam(''), 'prior,previous,1w,1m')
  assert.equal(compareParam('2026-09-30'), 'prior,previous,1w,1m,2026-09-30')
  assert.equal(comparisonKey('1w', ''), '1w')
  assert.equal(comparisonKey('custom', '2026-09-30'), 'custom')
  assert.equal(comparisonKey('custom', ''), null)
})

const strike = (k: number, gross: number): GammaStrikeRow => ({
  strike: k, moneyness: k / 100, moneyness_pct: k - 100, contracts: 2, with_exposure: 2, complete: true, call_gamma: null, put_gamma: null,
  call_gamma_source: null, put_gamma_source: null, signed_gex_proxy: gross / 2, delta_notional: null,
  open_interest: 1, call_open_interest: 1, put_open_interest: 0, gamma_oi: 1, call_gamma_oi: 1, put_gamma_oi: 0,
  gross_gamma_exposure: gross, call_gross_gamma_exposure: gross, put_gross_gamma_exposure: 0, delta_oi: 1, call_delta_oi: 1, put_delta_oi: 0
})
const fields = (gross: number | null) => ({
  open_interest: 1,
  gamma_oi: 1,
  gross_gamma_exposure: gross,
  call_gross_gamma_exposure: gross,
  put_gross_gamma_exposure: 0,
  signed_gex_proxy: gross,
  delta_oi: 1
})
const series = (key: string, status: 'ok' | 'no_data', points: Array<[number, number | null]>, changes?: GammaCompareSeries['changes']): GammaCompareSeries => ({
  key,
  label: key,
  status,
  requested_date: null,
  requested_at: null,
  reason: null,
  snapshot: null,
  actual_date: '2026-10-09',
  contract: 'CLZ6',
  contract_rank: 2,
  option_expiry: { selection: 'all', expiry: null, trading_class: null, expiry_kind: null },
  future_price: 100,
  coverage: null,
  points: points.map(([k, gross]) => ({ strike: k, ...fields(gross) })),
  changes
})

test('strike overlays merge by strike; strikes only in a comparison stay marked absent', () => {
  const rows = mergeStrikeRows([strike(95, 10), strike(100, 20)], [
    series('previous', 'ok', [[100, 2], [105, 4]]), series('1w', 'no_data', [[95, 99]]), series('1m', 'ok', [[95, 7]])
  ], 'gross', ['previous', '1w'])
  assert.deepEqual(rows.map(r => [r.strike, r.present, r.overlay_previous ?? null, r.overlay_1w ?? null]),
    [[95, true, null, null], [100, true, 2, null], [105, false, 4, null]])
})

test('change rows carry base and current values beside the server change; movers rank by |change|', () => {
  const now = series('current', 'ok', [[95, 12_000_000], [100, 5]])
  const before = series('previous', 'ok', [[95, 2_000_000], [90, 3]], [
    { strike: 100, presence: 'current_only', ...Object.fromEntries(Object.keys(fields(0)).map(k => [`${k}_change`, null])) } as never,
    {
      strike: 95,
      presence: 'both',
      gross_gamma_exposure_change: 10_000_000,
      call_gross_gamma_exposure_change: 10_000_000,
      put_gross_gamma_exposure_change: 0,
      signed_gex_proxy_change: 1,
      gamma_oi_change: 0,
      delta_oi_change: 0,
      open_interest_change: 0
    },
    { strike: 90, presence: 'base_only', ...Object.fromEntries(Object.keys(fields(0)).map(k => [`${k}_change`, null])) } as never
  ])
  const rows = changeRows(now, before)
  assert.deepEqual(rows.map(r => r.strike), [90, 95, 100])
  const r95 = rows.find(r => r.strike === 95)!
  assert.equal(r95.gross_gamma_exposure_base, 2_000_000)
  assert.equal(r95.gross_gamma_exposure_now, 12_000_000)
  assert.equal(r95.gross_gamma_exposure_change, 10_000_000)
  assert.equal(rows.find(r => r.strike === 90)!.gross_gamma_exposure_now, null)
  assert.deepEqual(topMovers(rows, 'gross_gamma_exposure').map(r => r.strike), [95])
  assert.deepEqual(changeRows(now, null), [])
})

test('profiles merge on the price axis with NULL where a snapshot has no grid point', () => {
  const point = (price: number, signed: number): GammaProfilePoint => ({
    price,
    shift: 0,
    gross_gamma_exposure: Math.abs(signed),
    call_gross_gamma_exposure: 0,
    put_gross_gamma_exposure: 0,
    call_contribution: 0,
    put_contribution: 0,
    signed_gex: signed
  })
  const rows = mergeProfiles(
    [
      {
        key: 'current',
        points: [
          point(
            90,
            -1
          ),
          point(
            100,
            2
          )
        ]
      },
      {
        key: 'previous',
        points: [
          point(
            95,
            3
          ),
          point(
            100,
            4
          )
        ]
      }
    ],
    'signed_gex'
  )
  assert.deepEqual(rows, [{ price: 90, current: -1 }, { price: 95, previous: 3 }, { price: 100, current: 2, previous: 4 }])
})

test('history parameters: rolling rank or one actual contract', () => {
  assert.deepEqual(historyParams('rolling', 1, 'CLZ6'), { rank: 1 })
  assert.deepEqual(historyParams('contract', 1, 'CLZ6'), { future: 'CLZ6' })
  assert.equal(historyParams('contract', 1, null), null)
  const point = {
    trading_date: '2026-10-12',
    contract: 'CLX6',
    future_price: 93.7,
    call_wall: { strike: 95 },
    put_wall: null,
    largest_gross_gamma_strike: 94,
    roll_event: true
  } as unknown as GammaSeriesPoint
  assert.deepEqual(
    wallRows([point]),
    [{
      trading_date: '2026-10-12',
      contract: 'CLX6',
      future_price: 93.7,
      call_wall: 95,
      put_wall: null,
      largest_gross_gamma_strike: 94,
      roll_event: true
    }]
  )
})

test('coverage flags anything under 90% and never rounds a gap up', () => {
  const base = { contracts: 1000, with_oi: 971, with_gamma: 948, with_exposure: 948, exposure_coverage: 0.948, complete: false }
  assert.deepEqual(coverageState({ ...base, gamma_coverage: 0.948, oi_coverage: 0.971 }), { gamma: 0.948, oi: 0.971, poor: false, unknown: false })
  assert.equal(coverageState({ ...base, gamma_coverage: 0.5, oi_coverage: 0.971 }).poor, true)
  assert.equal(coverageState(null).unknown, true)
  assert.equal(fmtCoverage(0.948), '94.8%')
  assert.equal(fmtCoverage(0.99996), '99.9%')
  assert.equal(fmtGex(12_000_000), '$12M /1%')
  assert.equal(fmtGex(-3_500_000, true), '−$3.5M /1%')
  assert.equal(fmtGex(null), '—')
})

test('rolling history lines split at each contract change, never joining two contracts', () => {
  const { rows, segments } = segmentByContract([
    { contract: 'CLX6', gross: 1 }, { contract: 'CLX6', gross: 2 }, { contract: 'CLZ6', gross: 9 }
  ], ['gross'])
  assert.equal(segments, 2)
  assert.deepEqual(rows.map(r => [r['gross#0'] ?? null, r['gross#1'] ?? null]), [[1, null], [2, null], [null, 9]])
  assert.equal(rows[2].gross, 9) // tooltips keep reading the original key
})
