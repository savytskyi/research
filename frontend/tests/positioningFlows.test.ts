import assert from 'node:assert/strict'
import { test } from 'node:test'
import { alignMarkets, buildMarket, categoryPoint, type CategoryLeg } from '../src/lib/positioningCategories.ts'
import {
  buildFlows, changeBand, decompose, driverText, flowCommentary, FLOW_SERIES, largestSince, quantile, sharedContractSize,
  trailingPercentile, unusualChange, WINDOWS
} from '../src/lib/positioningFlows.ts'
import { buildPositioning, type LegId, type PositioningView } from '../src/lib/specPositioning.ts'
import type { CotPoint } from '../shared/types/data.ts'

const UNIT = '(CONTRACTS OF 1,000 BARRELS)'
const cot = (date: string, over: Partial<CotPoint> = {}): CotPoint => ({
  date, value: null, openInterest: 1000,
  producerLong: 300, producerShort: 450, producerNet: -150,
  swapLong: 150, swapShort: 50, swapNet: 100, swapSpread: 20,
  managedLong: 200, managedShort: 80, managedNet: 120, managedSpread: 100,
  otherLong: 90, otherShort: 120, otherNet: -30, otherSpread: 90,
  nonreportableLong: 50, nonreportableShort: 90,
  managedNetPctOi: null, managedNetChange: null, managedNetZ3y: null,
  ...over
} as CotPoint)
const leg = (id: LegId, points: CotPoint[], contractUnit = UNIT): CategoryLeg => ({ id, contractUnit, points: points.map(categoryPoint) })
const weekly = (from: string, n: number) => Array.from(
  { length: n },
  (_, i) => new Date(Date.parse(`${from}T00:00:00Z`) + i * 7 * 86_400_000).toISOString().slice(
    0,
    10
  )
)
const close = (a: number | null | undefined, b: number, eps = 1e-9) => assert.ok(a != null && Math.abs(a - b) < eps, `${a} ≈ ${b}`)

function flows(view: PositioningView, legs: CategoryLeg[]) {
  const w = buildMarket('wti', legs)
  const b = buildMarket('brent', legs)
  return buildFlows(view, w, b, alignMarkets(w, b))
}

test('decomposition: four signed components that always sum to the net change', () => {
  assert.deepEqual(decompose(-44, 16), { newLongs: 0, longLiquidation: -44, shortCovering: 0, newShorts: -16, net: -60 })
  assert.deepEqual(decompose(10, -5), { newLongs: 10, longLiquidation: 0, shortCovering: 5, newShorts: 0, net: 15 })
  assert.deepEqual(decompose(-3, -8), { newLongs: 0, longLiquidation: -3, shortCovering: 8, newShorts: 0, net: 5 })
  assert.deepEqual(decompose(7, 9), { newLongs: 7, longLiquidation: 0, shortCovering: 0, newShorts: -9, net: -2 })
  for (const [l, s] of [[-44, 16], [10, -5], [-3, -8], [7, 9], [0, 0], [12.5, 12.5]]) {
    const c = decompose(l, s)
    close(c.newLongs + c.longLiquidation + c.shortCovering + c.newShorts, c.net)
    assert.ok(c.newLongs >= 0 && c.shortCovering >= 0 && c.longLiquidation <= 0 && c.newShorts <= 0)
  }
})

test('driver: net selling from falling longs, rising shorts or both (two-thirds rule); buying mirrored', () => {
  assert.match(
    driverText(decompose(
      -44.2,
      16.5
    )),
    /^Net selling came primarily from falling reported longs \(long liquidation\): falling longs −44\.2 mb \(73%\), rising shorts −16\.5 mb \(27%\)/
  )
  assert.match(driverText(decompose(-5, 20)), /^Net selling came primarily from rising reported shorts/)
  assert.match(driverText(decompose(-10, 10)), /^Net selling came from both falling reported longs and rising reported shorts/)
  assert.match(driverText(decompose(20, -2)), /^Net buying came primarily from rising reported longs/)
  assert.match(driverText(decompose(1, -20)), /^Net buying came primarily from falling reported shorts/)
  // Longs up while shorts rise more: selling is all from shorts, the long increase is reported as an offset.
  const offset = driverText(decompose(5, 25))
  assert.match(offset, /primarily from rising reported shorts/)
  assert.match(offset, /partly offset by .* \+5\.0 mb/)
  assert.equal(driverText(decompose(3, 3)), 'Net was unchanged.')
})

test('driver, combined report: reported positions, qualified trading reading and the option-delta caveat', () => {
  // Benchmark futures + options, week to 3 Nov 2026: longs −60.6 mb, shorts +17.3 mb.
  const text = driverText(decompose(-60.615, 17.34), 'combined')
  assert.match(
    text,
    /^Net selling came primarily from falling reported longs \(consistent with long liquidation, not proven\): falling longs −60\.6 mb \(78%\), rising shorts −17\.3 mb \(22%\)\./
  )
  assert.match(text, /delta-adjusted futures equivalents/)
  assert.match(text, /option deltas moving with price rather than from trades/)
  assert.doesNotMatch(driverText(decompose(-60.615, 17.34), 'futures'), /delta/)
})

test('units: contracts × parsed contract size → million barrels; contracts only when every leg shares one size', () => {
  assert.equal(sharedContractSize([1000, 1000, 1000]), 1000)
  assert.equal(sharedContractSize([1000, 500]), null)
  assert.equal(sharedContractSize([1000, undefined]), null)
  assert.equal(sharedContractSize([]), null)

  const dates = ['2026-10-27', '2026-11-03']
  const wti = leg('nymex_wti', [cot(dates[0]), cot(dates[1], { managedLong: 150, managedShort: 100 })])
  const same = flows('combined', [wti, leg('ice_brent', [cot(dates[0]), cot(dates[1], { managedLong: 180, managedShort: 90 })])])
  const r = same.rows.at(-1)!.series.mm
  assert.equal(same.barrelsPerContract, 1000)
  // WTI 150 − 100 = 50, Brent 180 − 90 = 90 contracts → 140 contracts = 0.14 mb; a week earlier 120 + 120 = 240.
  close(r.net, 0.14)
  assert.deepEqual(r.contracts, { long: 330, short: 190, net: 140 })
  assert.equal(r.change!.netContracts, -100)
  close(r.change!.net, -0.1)

  // Brent in 500-bbl contracts: barrels still add, contracts do not.
  const mixed = flows('combined', [wti, leg('ice_brent', [cot(dates[0]), cot(dates[1], { managedLong: 180, managedShort: 90 })], '(CONTRACTS OF 500 BARRELS)')])
  const m = mixed.rows.at(-1)!.series.mm
  assert.equal(mixed.barrelsPerContract, null)
  close(m.net, 0.05 + 0.045)
  assert.equal(m.contracts, null)
  assert.equal(m.change!.netContracts, null)
  close(m.change!.net, (0.05 + 0.045) - (0.12 + 0.06))
})

test('aggregation: like categories only, per view; spreads and non-reportables stay out and are reported separately', () => {
  const d = ['2026-10-27', '2026-11-03']
  const legs = [
    leg('nymex_wti', [cot(d[0]), cot(d[1], { managedLong: 210, otherShort: 100, managedSpread: 130, nonreportableLong: 70 })]),
    leg('ice_wti', [cot(d[0], { managedLong: 20, managedShort: 30 }), cot(d[1], { managedLong: 10, managedShort: 30 })]),
    leg('ice_brent', [cot(d[0]), cot(d[1], { managedShort: 120, otherLong: 100, swapSpread: 50 })])
  ]
  const wti = flows('wti', legs).rows.at(-1)!
  const brent = flows('brent', legs).rows.at(-1)!
  const all = flows('combined', legs).rows.at(-1)!
  // WTI = NYMEX + ICE WTI: MM long 210 + 10, short 80 + 30.
  close(wti.series.mm.long, 0.22)
  close(wti.series.mm.short, 0.11)
  close(wti.series.oth.short, (100 + 120) / 1000)
  for (const k of ['long', 'short', 'net'] as const) {
    for (const id of ['mm', 'oth', 'mm_oth'] as const) close(all.series[id][k], wti.series[id][k] + brent.series[id][k])
    close(all.series.mm_oth[k], all.series.mm[k] + all.series.oth[k])
  }
  // Spread and non-reportable changes leave every series untouched and appear on their own rows.
  close(wti.series.mm.change!.long, (210 + 10 - 200 - 20) / 1000)
  close(wti.spreads.mm.change!, 0.03 + 0)
  close(wti.nonreportable.change!.long, 0.02)
  close(brent.spreads.sd.change!, 0.03)
  close(all.spreads.mm.level, (130 + 100 + 100) / 1000)
  // Per-market changes reconcile with the combined change.
  close(all.markets.wti!.mm.change! + all.markets.brent!.mm.change!, all.series.mm.change!.net)
  assert.equal(FLOW_SERIES.mm_oth.official, false)
  assert.ok(!FLOW_SERIES.mm_oth.label.toLowerCase().includes('speculat'))
})

test('weeks: a gap in either market drops the combined week and the change after it; a market ahead is reported', () => {
  const d = weekly('2026-10-06', 5)
  const legs = [
    leg('nymex_wti', d.map(x => cot(x))),
    leg('ice_brent', [d[0], d[1], d[3]].map(x => cot(x)))
  ]
  const f = flows('combined', legs)
  assert.deepEqual(f.rows.map(r => r.week), [d[0], d[1], d[3]])
  assert.ok(f.rows[1].series.mm.change)
  assert.equal(f.rows[2].series.mm.change, null, 'never bridged across the missing week')
  assert.equal(f.rows[2].series.mm.flow, 'unknown')
  assert.deepEqual(f.ahead, [{ market: 'wti', week: d[4], date: d[4] }])
  assert.ok(f.gaps.includes(d[2]))
  // The WTI view itself is complete.
  assert.equal(flows('wti', legs).rows.length, 5)
})

test('percentiles: trailing window, point in time, minimum history', () => {
  const weeks = weekly('2020-01-07', 300)
  const values = weeks.map((_, i) => i)
  // Rising series: the latest value is the window maximum, (n − 1)/n of the window lies below.
  close(trailingPercentile(weeks, values, 299, 13, 12), 12 / 13 * 100)
  close(trailingPercentile(weeks, values, 299, 52, 47), 51 / 52 * 100)
  close(trailingPercentile(weeks, values, 299, 260, 234), 259 / 260 * 100)
  // Not enough weeks yet.
  assert.equal(trailingPercentile(weeks, values, 10, 13, 12), null)
  assert.equal(trailingPercentile(weeks, values, 200, 260, 234), null)
  // Gaps count against the minimum.
  const holes = values.map((v, i) => i > 285 && i < 299 && i % 2 ? null : v)
  assert.equal(trailingPercentile(weeks, holes, 299, 13, 12), null)
  // Later values never affect an earlier percentile.
  const later = [...values]
  later[299] = -1
  assert.equal(trailingPercentile(weeks, later, 298, 13, 12), trailingPercentile(weeks, values, 298, 13, 12))
  assert.deepEqual(WINDOWS.map(w => w.weeks), [13, 52, 260])
})

test('unusual weeks: 5th / 95th percentile band of weekly changes, 5 years else 1 year', () => {
  assert.equal(quantile([], 0.5), null)
  close(quantile([1, 2, 3, 4, 5], 0.5), 3)
  close(quantile([0, 10], 0.05), 0.5)
  const weeks = weekly('2020-01-07', 300)
  const changes: Array<number | null> = weeks.map((_, i) => i % 2 ? 1 : -1)
  changes[299] = -50
  const band = changeBand(weeks, changes, 299)!
  assert.equal(band.window, '5y')
  assert.equal(band.samples, 260)
  assert.equal(unusualChange(-50, band), 'selling')
  assert.equal(unusualChange(-1, band), null, 'a change equal to the band edge (a tie) is not flagged')
  assert.equal(unusualChange(-1.01, { ...band, low: -1 }), 'selling')
  assert.equal(unusualChange(3, { ...band, high: 2 }), 'buying')
  const short = changeBand(weeks.slice(0, 60), changes.slice(0, 60), 59)!
  assert.equal(short.window, '1y')
  assert.equal(changeBand(weeks.slice(0, 20), changes.slice(0, 20), 19), null)
  assert.equal(unusualChange(5, null), null)
})

/** Weekly MM history: steady ± 2 contract wiggles, then a large long liquidation in the final week. */
function history(n: number, finalLong: number, finalShort: number, baseLong = 400, baseShort = 100) {
  const d = weekly('2020-01-07', n)
  return d.map((x, i) => i === n - 1
    ? cot(x, { managedLong: finalLong, managedShort: finalShort })
    : cot(x, { managedLong: baseLong + (i % 2) * 2, managedShort: baseShort }))
}

test('commentary: largest selling, unusual flag, driver, and the sign of net for a low percentile', () => {
  const legs = [leg('nymex_wti', history(300, 250, 140)), leg('ice_brent', history(300, 400, 100))]
  const f = flows('combined', legs)
  const i = f.rows.length - 1
  const s = f.rows[i].series.mm
  // WTI 400/100 → 250/140 (Brent unchanged 400/100): Δ long −150, Δ short +40, Δ net −190 contracts; net 410.
  assert.equal(s.change!.netContracts, -190)
  close(s.components!.longLiquidation, -0.15)
  close(s.components!.newShorts, -0.04)
  assert.equal(s.components!.newLongs, 0)
  assert.equal(s.components!.shortCovering, 0)
  assert.equal(s.unusual, 'selling')
  assert.equal(s.flow, 'long_liquidation')
  assert.equal(s.pct.net['3m'], 0)
  assert.ok(s.net > 0)
  assert.equal(largestSince(f.rows, i, 'mm'), null)
  const text = flowCommentary(f.rows, i, 'mm', 'WTI + Brent').join(' ')
  assert.match(text, /reduced their net position by 0\.2 mb \(−19\d contracts\)/)
  assert.match(text, /largest weekly decline since the series starts/)
  assert.match(text, /unusually large selling/)
  assert.match(text, /primarily from falling reported longs/)
  assert.match(text, /net long \+0\.4 mb, at the 0th percentile of 3M/)
  assert.match(text, /historically low net length/)
  assert.doesNotMatch(text, /net short/i, 'a positive net at a low percentile is never described as net short')

  // A genuinely negative net is worded as net short.
  const neg = flows('wti', [leg('nymex_wti', history(60, 100, 300, 120, 300))])
  const negText = flowCommentary(neg.rows, neg.rows.length - 1, 'mm', 'WTI').join(' ')
  assert.match(negText, /net short −0\.2 mb/)
  assert.doesNotMatch(negText, /net long/)

  // largestSince finds the last week with an equal or bigger decline.
  const legs2 = [leg(
    'nymex_wti',
    [
      ...history(
        10,
        300,
        100
      ).slice(
        0,
        9
      ),
      cot(
        '2020-03-10',
        { managedLong: 250 }
      ),
      cot(
        '2020-03-17',
        { managedLong: 200 }
      ),
      cot(
        '2020-03-24',
        { managedLong: 190 }
      )
    ]
  )]
  const g = flows('wti', legs2)
  assert.equal(largestSince(g.rows, g.rows.length - 1, 'mm')!.week, '2020-03-17')
  assert.equal(largestSince(g.rows, 0, 'mm'), undefined)
})

test('managed-money summary: 3-month and 1-year percentiles alongside 5-year and full history', () => {
  const d = weekly('2020-01-07', 60)
  const points = d.map((x, i) => ({ date: x, managedNet: i === 59 ? -5 : 100 + i, openInterest: 1000 }))
  const p = buildPositioning(
    [{
      id: 'nymex_wti',
      contractUnit: UNIT,
      points
    }],
    {
      wti: [],
      brent: []
    },
    {
      start: '2020-01-01',
      now: Date.parse('2021-03-01T00:00:00Z')
    }
  )
  const s = p.stats.wti
  assert.equal(s.percentile3m, 0)
  assert.equal(s.percentile1y, 0)
  const q = buildPositioning(
    [{
      id: 'nymex_wti',
      contractUnit: UNIT,
      points: points.slice(
        0,
        10
      )
    }],
    {
      wti: [],
      brent: []
    },
    {
      start: '2020-01-01',
      now: Date.parse('2020-04-01T00:00:00Z')
    }
  )
  assert.equal(q.stats.wti.percentile3m, null, 'fewer than 12 weeks')
  assert.equal(q.stats.wti.percentile1y, null)
})
