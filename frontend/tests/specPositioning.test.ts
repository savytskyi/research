import assert from 'node:assert/strict'
import { test } from 'node:test'
import { alignedDomains, barrelsPerContract, buildPositioning, percentileOf, priceAt, weekKey, type LegInput, type LegPoint } from '../src/lib/specPositioning.ts'

// Legs as /api/cot returns them (managed-money net, open interest, contract units); prices as /api/fred wti_daily / brent_daily.
const UNIT = '(CONTRACTS OF 1,000 BARRELS)'
const pt = (date: string, managedNet: number | null, openInterest = 1_000_000): LegPoint => ({ date, managedNet, openInterest })
const leg = (id: LegInput['id'], points: LegPoint[], contractUnit = UNIT): LegInput => ({ id, contractUnit, points })
const NOW = Date.parse('2026-10-29T12:00:00Z')

test('contract size is parsed from COT contract units', () => {
  assert.equal(barrelsPerContract('(CONTRACTS OF 1,000 BARRELS)'), 1000)
  assert.equal(barrelsPerContract('1000 US barrels per lot'), 1000)
  assert.equal(barrelsPerContract('(CONTRACTS OF 25 METRIC TONS)'), null)
})

test('report weeks pair a holiday-shifted Monday with the Tuesday report', () => {
  assert.equal(weekKey('2025-11-10'), '2025-11-11')
  assert.equal(weekKey('2025-11-11'), '2025-11-11')
  assert.equal(weekKey('2025-11-16'), '2025-11-11')
  assert.equal(weekKey('2025-11-17'), '2025-11-18')
})

test('prices are never taken from after the position date', () => {
  const prices = [{ date: '2026-10-16', value: 80 }, { date: '2026-10-19', value: null }, { date: '2026-10-21', value: 90 }]
  assert.deepEqual(priceAt(prices, '2026-10-20'), { price: 80, date: '2026-10-16' })
  assert.equal(priceAt(prices, '2026-10-20', 3), null)
  assert.deepEqual(priceAt(prices, '2026-10-21'), { price: 90, date: '2026-10-21' })
})

test('net length is summed in barrels and notional uses each leg\'s own benchmark', () => {
  const positioning = buildPositioning([
    leg('nymex_wti', [pt('2026-10-13', 40_000, 2_000_000), pt('2026-10-20', 36_000, 2_000_000)]),
    leg('ice_wti', [pt('2026-10-13', -5_000, 750_000), pt('2026-10-20', -4_000, 750_000)]),
    leg('ice_brent', [pt('2026-10-13', 200_000, 2_600_000), pt('2026-10-20', 220_000, 2_600_000)])
  ], {
    wti: [
      {
        date: '2026-10-13',
        value: 100
      },
      {
        date: '2026-10-20',
        value: 110
      }
    ],
    brent: [
      {
        date: '2026-10-13',
        value: 120
      },
      {
        date: '2026-10-20',
        value: 115
      }
    ]
  }, { now: NOW })

  const latest = positioning.stats.combined.latest!
  assert.equal(latest.mb, 252)
  // (36,000 − 4,000) × 1,000 bbl × $110 + 220,000 × 1,000 bbl × $115
  assert.ok(Math.abs(latest.usdBn! - (32_000_000 * 110 + 220_000_000 * 115) / 1e9) < 1e-9)
  assert.ok(Math.abs(latest.pctOi! - 252 / 5350 * 100) < 1e-9)
  assert.equal(positioning.stats.combined.change, 252 - 235)
  assert.equal(positioning.stats.wti.latest!.mb, 32)
  assert.equal(positioning.stats.brent.latest!.mb, 220)
  assert.equal(positioning.stats.brent.latest!.usdBn, 220 * 115 / 1000)
})

test('a week missing one leg is left empty and breaks the weekly change', () => {
  const positioning = buildPositioning([
    leg('nymex_wti', [pt('2026-10-06', 10_000), pt('2026-10-13', 20_000), pt('2026-10-20', 30_000)]),
    leg('ice_brent', [pt('2026-10-06', 100_000), pt('2026-10-20', 120_000)])
  ], {
    wti: [
      {
        date: '2026-10-01',
        value: 80
      },
      {
        date: '2026-10-13',
        value: 80
      },
      {
        date: '2026-10-20',
        value: 80
      }
    ],
    brent: [
      {
        date: '2026-10-06',
        value: 85
      },
      {
        date: '2026-10-20',
        value: 85
      }
    ]
  }, { now: NOW })
  const combined = positioning.rows.combined
  assert.deepEqual(combined.map(r => r.mb), [110, null, 150])
  assert.deepEqual(combined[1].missing, ['ice_brent'])
  assert.equal(positioning.stats.combined.change, null)
  assert.deepEqual(positioning.stats.combined.incompleteWeeks, ['2026-10-13'])
  // WTI alone is complete, so its change is available.
  assert.equal(positioning.stats.wti.change, 10)
})

test('a leg that already reported a newer week is flagged, not mixed with stale legs', () => {
  const positioning = buildPositioning([
    leg('nymex_wti', [pt('2026-10-13', 10_000), pt('2026-10-20', 20_000)]),
    leg('ice_brent', [pt('2026-10-13', 100_000)])
  ], { wti: [{ date: '2026-10-20', value: 80 }], brent: [{ date: '2026-10-13', value: 85 }] }, { now: NOW })
  assert.equal(positioning.stats.combined.latest!.week, '2026-10-13')
  assert.deepEqual(positioning.stats.combined.ahead, [{ id: 'nymex_wti', date: '2026-10-20' }])
  assert.equal(positioning.stats.wti.latest!.week, '2026-10-20')
})

test('missing prices leave the notional empty but keep barrels', () => {
  const positioning = buildPositioning([leg('ice_brent', [pt('2026-10-20', 100_000)])],
    { wti: [], brent: [{ date: '2026-10-01', value: 85 }] }, { now: NOW })
  assert.equal(positioning.stats.brent.latest!.mb, 100)
  assert.equal(positioning.stats.brent.latest!.usdBn, null)
  assert.deepEqual(positioning.stats.brent.noPriceWeeks, ['2026-10-20'])
})

test('percentile uses history up to the latest week only; observations before the start are ignored', () => {
  const dates = ['2010-12-28', '2011-01-04', '2011-01-11', '2011-01-18', '2011-01-25']
  const nets = [999_000, 10_000, 30_000, 20_000, 25_000]
  const positioning = buildPositioning([leg('nymex_wti', dates.map((d, i) => pt(d, nets[i])))],
    { wti: dates.map(date => ({ date, value: 50 })), brent: [] }, { now: NOW })
  assert.equal(positioning.rows.wti.length, 4)
  assert.equal(positioning.stats.wti.percentileAll, percentileOf(25, [10, 30, 20, 25]))
  assert.equal(positioning.stats.wti.percentileAll, 50)
  assert.equal(positioning.stats.wti.peak!.week, '2011-01-11')
})

test('contract size changes and duplicate reports in a week are rejected', () => {
  assert.throws(
    () => buildPositioning(
      [leg(
        'nymex_wti',
        [
          {
            ...pt(
              '2026-10-13',
              1
            ),
            contractUnit: UNIT
          },
          {
            ...pt(
              '2026-10-20',
              1
            ),
            contractUnit: '(CONTRACTS OF 100 BARRELS)'
          }
        ]
      )],
      {
        wti: [],
        brent: []
      }
    ),
    /contract size changes/
  )
  assert.throws(() => buildPositioning([leg('nymex_wti', [pt('2026-10-12', 1), pt('2026-10-13', 1)])], { wti: [], brent: [] }), /two reports/)
})

test('stale legs carry the COT release status', () => {
  const positioning = buildPositioning([leg('nymex_wti', [pt('2026-10-06', 1)])], { wti: [], brent: [] }, { now: NOW })
  assert.equal(positioning.coverage[0].status?.state, 'overdue')
  const fresh = buildPositioning([leg('nymex_wti', [pt('2026-10-20', 1)])], { wti: [], brent: [] }, { now: NOW })
  assert.equal(fresh.coverage[0].status?.state, 'current')
})

test('dual axes share the zero line', () => {
  const { left, right } = alignedDomains([-200, 1200], [-20, 80])
  assert.ok(Math.abs(-left[0] / (left[1] - left[0]) - -right[0] / (right[1] - right[0])) < 1e-12)
  assert.deepEqual(right, [-20, 80])
})
