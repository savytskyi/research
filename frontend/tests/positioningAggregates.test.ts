import assert from 'node:assert/strict'
import { test } from 'node:test'
import { alignMarkets, buildMarket, categoryPoint, MIN_ROLLING_WEEKS, type CategoryLeg } from '../src/lib/positioningCategories.ts'
import { AGGREGATES, buildAggregates, divergenceText, EXCLUDED, levelExtreme, marketSide } from '../src/lib/positioningAggregates.ts'
import { positioningLabel } from '../shared/lib/positioningTerms.ts'
import type { LegId } from '../src/lib/specPositioning.ts'
import type { CotPoint } from '../shared/types/data.ts'

// Contracts as /api/cot returns them. The fixture closes the OI identity (see positioningCategories.test.ts):
// long side 300 + 150 + 200 + 90 + spreads 210 + NR 50 = 1,000; short side 450 + 50 + 80 + 120 + 210 + 90 = 1,000.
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

function build(wti: CategoryLeg[], brent: CategoryLeg[]) {
  const legs = [...wti, ...brent]
  const w = buildMarket('wti', legs)
  const b = buildMarket('brent', legs)
  return { w, b, agg: buildAggregates(alignMarkets(w, b), [...w.legs, ...b.legs]) }
}

test('category mapping: MM is managed money only; the wider series adds other reportables and nothing else', () => {
  assert.deepEqual(AGGREGATES.mm.categories, ['mm'])
  assert.deepEqual(AGGREGATES.mm_oth.categories, ['mm', 'oth'])
  assert.equal(AGGREGATES.mm.official, true)
  assert.equal(AGGREGATES.mm_oth.official, false, 'MM + OTH is an analyst aggregate, not an official "speculative" category')
  assert.ok(!AGGREGATES.mm_oth.label.toLowerCase().includes('speculat'), 'never labelled speculative')
  for (const excluded of ['PMPU', 'Swap dealers', 'Non-reportables', 'Spread']) assert.ok(EXCLUDED.some(e => e.label.includes(excluded)), excluded)

  // Changing PMPU, swap dealers, non-reportables or spreads leaves both aggregates unchanged.
  const base = build([leg('nymex_wti', [cot('2026-10-27')])], [leg('ice_brent', [cot('2026-10-27')])]).agg.rows[0]
  const other = build(
    [leg(
      'nymex_wti',
      [cot(
        '2026-10-27',
        {
          producerLong: 250,
          producerShort: 400,
          swapLong: 200,
          swapShort: 100,
          swapSpread: 20,
          nonreportableLong: 50,
          nonreportableShort: 90
        }
      )]
    )],
    [leg('ice_brent', [cot('2026-10-27', { managedSpread: 60, otherSpread: 130 })])]
  ).agg.rows[0]
  for (const id of ['mm', 'mm_oth'] as const) {
    assert.equal(other.values[id].long, base.values[id].long)
    assert.equal(other.values[id].short, base.values[id].short)
  }
})

test('normalization: contracts × reported contract size, million barrels, gross positives and net = long − short', () => {
  const row = build([leg('nymex_wti', [cot('2026-10-27')])], [leg('ice_brent', [cot('2026-10-27')], '(CONTRACTS OF 500 BARRELS)')]).agg.rows[0]
  // WTI: MM 200/80 contracts × 1,000 bbl = 0.2/0.08 mb. Brent: × 500 bbl = 0.1/0.04 mb.
  close(row.values.mm.wti.long, 0.2)
  close(row.values.mm.brent.long, 0.1)
  close(row.values.mm.long, 0.3)
  close(row.values.mm.short, 0.12)
  close(row.values.mm.net, 0.18)
  // MM + OTH: WTI (200 + 90) / (80 + 120); Brent half of that.
  close(row.values.mm_oth.wti.net, 0.09)
  close(row.values.mm_oth.brent.net, 0.045)
  close(row.values.mm_oth.net, 0.135)
  assert.ok(row.values.mm.short > 0 && row.values.mm_oth.short > 0, 'shorts are gross positive quantities')
  close(row.oiMb, 1.5)
  close(row.values.mm.netPctOi, 12)
})

test('consistency: wider net = MM net + OTH net, totals = WTI + Brent, and agree with the per-market categories', () => {
  const dates = weekly('2026-01-06', 12)
  const { w, b, agg } = build(
    [leg('nymex_wti', dates.map((d, i) => cot(d, { managedLong: 200 + i * 7, otherShort: 120 + i * 3, nonreportableShort: 90 - i * 3 }))),
      leg('ice_wti', dates.map((d, i) => cot(d, { managedShort: 80 + i, nonreportableShort: 90 - i })))],
    [leg('ice_brent', dates.map((d, i) => cot(d, { otherLong: 90 + i * 5, nonreportableLong: 50 - i * 5 })))]
  )
  assert.equal(agg.rows.length, 12)
  agg.rows.forEach((r, i) => {
    for (const id of ['mm', 'mm_oth'] as const) {
      const v = r.values[id]
      close(v.net, v.long - v.short)
      close(v.long, v.wti.long + v.brent.long)
      close(v.short, v.wti.short + v.brent.short)
      close(v.wti.net, marketSide(w.rows[i], id).net)
      close(v.brent.net, marketSide(b.rows[i], id).net)
    }
    close(r.values.mm.net, w.rows[i].categories.mm.net + b.rows[i].categories.mm.net)
    close(r.gap.net, w.rows[i].categories.oth.net + b.rows[i].categories.oth.net)
    close(r.values.mm_oth.net, r.values.mm.net + r.gap.net)
    if (i > 0) {
      close(r.values.mm_oth.change1w.net, r.values.mm.change1w.net! + r.gap.change1w!)
      close(r.values.mm.change1w.net, r.values.mm.net - agg.rows[i - 1].values.mm.net)
    }
    if (i >= 4) close(r.values.mm.change4w.net, r.values.mm.net - agg.rows[i - 4].values.mm.net)
    else assert.equal(r.values.mm.change4w.net, null)
  })
})

test('weeks: only weeks both markets report; holiday Monday pairs with Tuesday; a gap blocks the weekly change', () => {
  const { agg } = build(
    [leg('nymex_wti', [cot('2026-10-13'), cot('2026-10-19'), cot('2026-11-03')])],
    [leg('ice_brent', [cot('2026-10-13'), cot('2026-10-20'), cot('2026-10-27'), cot('2026-11-03')])]
  )
  assert.deepEqual(agg.rows.map(r => r.week), ['2026-10-13', '2026-10-20', '2026-11-03'])
  assert.equal(agg.rows[1].wtiDate, '2026-10-19')
  assert.equal(agg.rows[1].brentDate, '2026-10-20')
  assert.equal(agg.rows[1].date, '2026-10-20')
  assert.notEqual(agg.rows[1].values.mm.change1w.net, null)
  assert.equal(agg.rows[2].values.mm.change1w.net, null, 'no change across the missing 27 Oct week')
  assert.equal(agg.rows[2].gap.change1w, null)
})

test('percentiles are point in time and the rolling window needs enough weeks', () => {
  const dates = weekly('2023-01-03', MIN_ROLLING_WEEKS + 10)
  const points = (n: number) => dates.slice(0, n).map((d, i) => cot(d, { managedLong: 200 + (i % 17) * 3, nonreportableLong: 50 - (i % 17) * 3 }))
  const short = build([leg('nymex_wti', points(MIN_ROLLING_WEEKS + 2))], [leg('ice_brent', points(MIN_ROLLING_WEEKS + 2))]).agg
  const long = build([leg('nymex_wti', points(dates.length))], [leg('ice_brent', points(dates.length))]).agg
  short.rows.forEach((r, i) => assert.deepEqual(long.rows[i].values, r.values, `week ${r.week} unchanged by later weeks`))
  assert.equal(long.rows[MIN_ROLLING_WEEKS - 2].values.mm.pctRolling.net, null)
  assert.notEqual(long.rows[MIN_ROLLING_WEEKS - 1].values.mm.pctRolling.net, null)
  assert.notEqual(long.rows[0].values.mm.pctAll.net, null)
})

test('divergence wording decomposes the change and keeps the corrected net-long terminology', () => {
  const dates = weekly('2026-10-06', 5)
  // MM long falls 10 contracts a week in each market while other-reportables long rises 9.
  const pts = dates.map((d, i) => cot(d, { managedLong: 200 - i * 10, otherLong: 90 + i * 9, nonreportableLong: 50 + i }))
  // 1,000,000-bbl contracts keep the arithmetic readable: one contract = 1 mb.
  const big = '(CONTRACTS OF 1,000,000 BARRELS)'
  const last = build([leg('nymex_wti', pts, big)], [leg('ice_brent', pts, big)]).agg.rows.at(-1)!
  close(last.values.mm.change1w.net, -20)
  close(last.gap.change1w, 18)
  const text = divergenceText(last, 'change1w')!
  assert.match(text, /^Managed-money net fell −20\.0 mb over the week; other-reportables net rose \+18\.0 mb, so MM \+ OTH net fell −2\.0 mb\./)
  assert.match(text, /offset 90% of the managed-money change/)
  assert.doesNotMatch(text, /bullish|bearish|buy|sell signal/i)
  assert.equal(levelExtreme(5), 'low')
  assert.equal(levelExtreme(95), 'high')
  assert.equal(levelExtreme(50), null)
  assert.equal(levelExtreme(null), null)
  assert.equal(positioningLabel(last.values.mm.net, levelExtreme(3)), 'Net long · Historically low net length')
})

test('a Brent week reported before WTI is listed as ahead, never summed with the older WTI week', () => {
  const weeks = weekly('2026-10-27', 3)  // 27 Oct, 3 Nov, 10 Nov
  const { agg } = build([leg('nymex_wti', weeks.slice(0, 2).map(d => cot(d)))], [leg('ice_brent', weeks.map(d => cot(d)))])
  const latest = agg.rows.at(-1)!
  assert.equal(latest.wtiDate, '2026-11-03')
  assert.equal(latest.brentDate, '2026-11-03', 'the basket week pairs the same report week only')
  assert.deepEqual(agg.ahead.map(a => [a.market, a.date]), [['brent', '2026-11-10']])
  assert.ok(agg.rows.every(r => r.wtiDate.slice(0, 10) <= '2026-11-03' && r.brentDate <= '2026-11-03'))
})
