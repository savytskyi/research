import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  alignMarkets, buildMarket, calendarRows, categoryPoint, CATEGORY_IDS, MIN_ROLLING_WEEKS, type CategoryLeg, type CategoryPoint
} from '../src/lib/positioningCategories.ts'
import type { LegId } from '../src/lib/specPositioning.ts'
import type { CotPoint } from '../shared/types/data.ts'

// Points as /api/cot returns them (contracts), mapped by categoryPoint. Default fixture closes the OI identity:
// long side 300 + 150 + 200 + 90 + spreads (20 + 100 + 90) + NR 50 = 1,000; short side 450 + 50 + 80 + 120 + 210 + 90 = 1,000.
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

test('API fields map to the four categories; non-reportables stay outside them', () => {
  const p: CategoryPoint = categoryPoint(cot('2026-10-27'))
  assert.deepEqual(p.long, { pmpu: 300, sd: 150, mm: 200, oth: 90 })
  assert.deepEqual(p.short, { pmpu: 450, sd: 50, mm: 80, oth: 120 })
  assert.deepEqual(p.spread, { pmpu: 0, sd: 20, mm: 100, oth: 90 })
  assert.equal(p.nonreportableLong, 50)
  assert.deepEqual(CATEGORY_IDS, ['pmpu', 'sd', 'mm', 'oth'])
})

test('a derived file written before other reportables were collected is a gap, not zero', () => {
  const m = buildMarket('wti', [leg('nymex_wti', [cot('2026-10-27', { otherLong: undefined, otherShort: undefined, otherSpread: undefined })])])
  assert.equal(m.rows.length, 0)
  assert.match(m.gaps[0].reason, /no OTH long, OTH short, OTH spread/)
})

test('contracts convert to million barrels with the reported contract size', () => {
  const m = buildMarket('wti', [leg('nymex_wti', [cot('2026-10-27')])])
  const sd = m.rows[0].categories.sd
  assert.equal(sd.long, 0.15) // 150 contracts × 1,000 bbl
  assert.equal(sd.net, 0.1)
  assert.equal(m.rows[0].oiMb, 1)
  assert.equal(m.barrelsPerContract.nymex_wti, 1000)
  const half = buildMarket('wti', [leg('nymex_wti', [cot('2026-10-27')], '(CONTRACTS OF 500 BARRELS)')])
  assert.equal(half.rows[0].categories.sd.net, 0.05)
  assert.throws(
    () => buildMarket(
      'wti',
      [leg(
        'nymex_wti',
        [
          cot('2026-10-20'),
          {
            ...cot('2026-10-27'),
            contractUnit: '(CONTRACTS OF 500 BARRELS)'
          }
        ]
      )]
    ),
    /contract size changes/
  )
  assert.throws(() => buildMarket('wti', [leg('nymex_wti', [cot('2026-10-27')], '(CONTRACTS OF 42,000 U.S. GALLONS)')]), /unreadable contract unit/)
})

test('shares of open interest include spreads and close to 100% with non-reportables', () => {
  const row = buildMarket('brent', [leg('ice_brent', [cot('2026-10-27')])]).rows[0]
  assert.equal(row.categories.mm.longShare, 30) // (200 + 100) / 1,000
  assert.equal(row.categories.mm.shortShare, 18) // (80 + 100) / 1,000
  assert.equal(row.categories.mm.grossShare, 24)
  assert.equal(row.categories.pmpu.longShare, 30)
  const sum = (side: 'longShare' | 'shortShare' | 'grossShare') =>
    CATEGORY_IDS.reduce((s, c) => s + row.categories[c][side]!, 0) + row.nonreportable[side]!
  for (const side of ['longShare', 'shortShare', 'grossShare'] as const) assert.ok(Math.abs(sum(side) - 100) < 1e-9, side)
  assert.ok(Math.abs(row.categories.sd.netPctOi - 10) < 1e-9)
})

test('a week whose open interest does not close keeps positions but no shares', () => {
  const m = buildMarket('brent', [leg('ice_brent', [cot('2026-10-20'), cot('2026-10-27', { openInterest: 1100 })])])
  assert.equal(m.rows[1].categories.sd.net, 0.1)
  assert.equal(m.rows[1].categories.sd.longShare, null)
  assert.deepEqual(m.identityBreaks, ['2026-10-27'])
  assert.equal(m.rows[0].sharesValid, true)
})

test('weekly and 4-week changes need a report exactly 7 or 28 days earlier', () => {
  const dates = ['2026-09-08', '2026-09-15', '2026-09-22', '2026-10-06', '2026-10-13']
  const m = buildMarket('wti', [leg('nymex_wti', dates.map((d, i) => cot(d, { swapLong: 150 + 10 * i })))])
  const sd = (week: string) => m.rows.find(r => r.week === week)!.stats.sd
  assert.equal(m.rows.length, 5) // 2026-09-29 is missing
  assert.deepEqual(m.gaps, [{ week: '2026-09-29', reason: 'NYMEX WTI: no report' }])
  assert.ok(Math.abs(sd('2026-09-15').change1w.net! - 0.01) < 1e-12)
  assert.equal(sd('2026-10-06').change1w.net, null) // previous week is the gap
  assert.ok(Math.abs(sd('2026-10-13').change1w.long! - 0.01) < 1e-12)
  assert.equal(sd('2026-10-13').change1w.short, 0)
  assert.ok(Math.abs(sd('2026-10-13').change4w.net! - 0.03) < 1e-12) // vs 2026-09-15
  assert.ok(Math.abs(sd('2026-10-06').change4w.net! - 0.03) < 1e-12) // vs 2026-09-08
  assert.equal(sd('2026-09-22').change4w.net, null)
})

test('a WTI week missing ICE WTI is a gap for the summed market; a holiday-shifted Monday report still pairs', () => {
  const m = buildMarket('wti', [
    leg('nymex_wti', [cot('2025-11-04'), cot('2025-11-10'), cot('2025-11-18')]),
    leg('ice_wti', [cot('2025-11-04'), cot('2025-11-11')]),
    leg('ice_brent', [cot('2025-11-04')])
  ])
  assert.deepEqual(m.legs, ['nymex_wti', 'ice_wti'])
  assert.deepEqual(m.rows.map(r => r.week), ['2025-11-04', '2025-11-11'])
  assert.deepEqual(m.rows[1].legDates, { nymex_wti: '2025-11-10', ice_wti: '2025-11-11' })
  assert.equal(m.rows[1].date, '2025-11-11')
  assert.equal(m.rows[1].categories.sd.long, 0.3) // both legs
  assert.deepEqual(m.gaps, [{ week: '2025-11-18', reason: 'ICE WTI: no report' }])
  assert.throws(() => buildMarket('wti', [leg('nymex_wti', [cot('2025-11-10'), cot('2025-11-11')])]), /two reports/)
})

test('rolling percentiles use only the trailing window up to each week and need enough history', () => {
  const dates = weekly('2020-01-07', 200)
  const nets = dates.map((_, i) => i % 7) // repeating 0..6
  const m = buildMarket('wti', [leg('nymex_wti', dates.map((d, i) => cot(d, { swapLong: 50 + nets[i], swapShort: 50 })))])
  assert.equal(m.rows[MIN_ROLLING_WEEKS - 2].stats.sd.pctRolling, null)
  assert.notEqual(m.rows[MIN_ROLLING_WEEKS - 1].stats.sd.pctRolling, null)
  const last = m.rows.at(-1)!
  assert.equal(last.stats.sd.rollingWeeks, 156)
  const window = nets.slice(-156)
  assert.equal(last.stats.sd.pctRolling, window.filter(v => v < nets.at(-1)!).length / 156 * 100)
  // Expanding percentile at week 10 ignores weeks 11+.
  assert.equal(m.rows[9].stats.sd.pctAll, nets.slice(0, 10).filter(v => v < nets[9]).length / 10 * 100)
  // Weeks before the start date are ignored.
  const late = buildMarket('wti', [leg('nymex_wti', dates.map(d => cot(d)))], { start: '2023-01-01' })
  assert.ok(late.rows[0].week >= '2023-01-01')
})

test('net-long and net-short weeks are counted for the structural comparison', () => {
  const m = buildMarket('wti', [leg('nymex_wti', [cot('2026-10-13', { swapShort: 300 }), cot('2026-10-20', { swapShort: 300 }), cot('2026-10-27')])])
  assert.deepEqual(m.signs.sd, { weeks: 3, netLong: 1, netShort: 2, recentWeeks: 3, recentNetLong: 1, recentNetShort: 2 })
})

test('WTI and Brent align by report week and unmatched weeks are listed', () => {
  const wti = buildMarket('wti', [leg('nymex_wti', [cot('2025-11-04'), cot('2025-11-10'), cot('2025-11-18')])])
  const brent = buildMarket('brent', [leg('ice_brent', [cot('2025-10-28'), cot('2025-11-04'), cot('2025-11-11')])])
  const a = alignMarkets(wti, brent)
  assert.deepEqual(a.aligned.map(x => x.week), ['2025-11-04', '2025-11-11'])
  assert.equal(a.aligned[1].dateGapDays, 1)
  assert.deepEqual(a.wtiOnly, ['2025-11-18'])
  assert.deepEqual(a.brentOnly, ['2025-10-28'])
  assert.equal(a.correlation.sd.r, null) // too few weeks
})

test('cross-market correlation uses aligned weekly changes', () => {
  const dates = weekly('2024-01-02', 60)
  const wti = buildMarket('wti', [leg('nymex_wti', dates.map((d, i) => cot(d, { managedLong: 200 + (i % 2 ? 10 : 0) + i })))])
  const brent = buildMarket('brent', [leg('ice_brent', dates.map((d, i) => cot(d, { managedLong: 200 + (i % 2 ? 20 : 0) })))])
  const a = alignMarkets(wti, brent)
  assert.equal(a.correlation.mm.n, 59)
  assert.ok(a.correlation.mm.r! > 0.99)
})

test('publication lag uses estimated release dates and only live first-seen dates', () => {
  const m = buildMarket('brent', [leg('ice_brent', [
    { ...cot('2026-10-13'), availableDate: '2026-10-30' } as CotPoint, // backfilled
    { ...cot('2026-10-20'), availableDate: '2026-10-30', reportFirstSeenDate: '2026-10-24' } as CotPoint,
    { ...cot('2026-10-27'), availableDate: '2026-10-30', estimatedReleaseDate: '2026-11-02' } as CotPoint
  ])])
  assert.deepEqual(m.publicationLag.firstSeen, { weeks: 2, medianDays: 3.5, maxDays: 4 })
  assert.deepEqual(m.publicationLag.estimated, { weeks: 3, medianDays: 3, maxDays: 6 })
  assert.equal(m.rows[2].release, '2026-11-02')
})

test('calendar rows keep gaps as nulls', () => {
  const rows = calendarRows([{ week: '2026-10-06' }, { week: '2026-10-20' }])
  assert.deepEqual(rows.map(r => r.row?.week ?? null), ['2026-10-06', null, '2026-10-20'])
})

test('sign and paired correlation windows do not reach across multi-year gaps', () => {
  const points = ['2022-10-04', '2022-10-11', '2026-10-06', '2026-10-13'].map(d => cot(d))
  const wti = buildMarket('wti', [leg('nymex_wti', points)])
  const brent = buildMarket('brent', [leg('ice_brent', points)])
  assert.equal(wti.signs.sd.recentWeeks, 2)
  assert.equal(alignMarkets(wti, brent).correlation.sd.n, 1)
})
