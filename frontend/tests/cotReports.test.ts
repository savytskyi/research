import assert from 'node:assert/strict'
import { test } from 'node:test'
import { alignMarkets, buildMarket, categoryPoint, type CategoryLeg } from '../src/lib/positioningCategories.ts'
import { buildFlows } from '../src/lib/positioningFlows.ts'
import { buildAggregates } from '../src/lib/positioningAggregates.ts'
import {
  buildPositioning, COVERAGE_OPTIONS, coverageLegs, DEFAULT_COVERAGE, LEGS, legCotId, legReport, REPORT_OPTIONS, REPORTS,
  type CotReport, type LegId, type MarketCoverage, type PositioningView
} from '../src/lib/specPositioning.ts'
import type { CotPoint } from '../shared/types/data.ts'

// Futures Only / Futures + Options selector of the Speculative Oil Positioning panel. The combined report already contains
// the futures positions, so a view takes every leg from one report and the two are never added together.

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
const close = (a: number | null | undefined, b: number, eps = 1e-9) => assert.ok(a != null && Math.abs(a - b) < eps, `${a} ≈ ${b}`)

// Invented long and short counts for two weekly reports (contracts of 1,000 bbl).
type Week = [mmLong: number, mmShort: number, othLong: number, othShort: number]
const SYNTHETIC: Record<CotReport, Record<LegId, { '2026-10-27': Week; '2026-11-03': Week }>> = {
  futures: {
    nymex_wti: { '2026-10-27': [140000, 110000, 150000, 100000], '2026-11-03': [128000, 111000, 156000, 95000] },
    ice_wti: { '2026-10-27': [16000, 25000, 41000, 54000], '2026-11-03': [15000, 27000, 42000, 56000] },
    ice_brent: { '2026-10-27': [280000, 90000, 145000, 230000], '2026-11-03': [244000, 101000, 150000, 174000] }
  },
  combined: {
    nymex_wti: { '2026-10-27': [186000, 79000, 154000, 81000], '2026-11-03': [170000, 81000, 165000, 79000] },
    ice_wti: { '2026-10-27': [20000, 15000, 47000, 57000], '2026-11-03': [19000, 18000, 46000, 54000] },
    ice_brent: { '2026-10-27': [320000, 90000, 150000, 250000], '2026-11-03': [274000, 102000, 160000, 190000] }
  }
}

function legs(report: CotReport, ids: LegId[]): CategoryLeg[] {
  return ids.map(id => ({
    id, contractUnit: UNIT,
    points: Object.entries(SYNTHETIC[report][id]).map(([date, [ml, ms, ol, os]]) => categoryPoint(cot(date, {
      managedLong: ml, managedShort: ms, managedNet: ml - ms, otherLong: ol, otherShort: os, otherNet: ol - os, contractUnit: UNIT
    } as Partial<CotPoint>)))
  }))
}
function flows(view: PositioningView, input: CategoryLeg[]) {
  const w = buildMarket('wti', input)
  const b = buildMarket('brent', input)
  return buildFlows(view, w, b, alignMarkets(w, b))
}
const ALL: LegId[] = ['nymex_wti', 'ice_wti', 'ice_brent']
const BENCHMARK: LegId[] = ['nymex_wti', 'ice_brent']

test('report ids: combined legs read their own *_fo histories; futures-only ids are unchanged', () => {
  assert.deepEqual(ALL.map(id => legCotId(id, 'futures')), ['wti', 'wti_ice', 'brent'])
  assert.deepEqual(ALL.map(id => legCotId(id, 'combined')), ['wti_fo', 'wti_ice_fo', 'brent_fo'])
  assert.deepEqual(REPORT_OPTIONS.map(o => o.label), ['Futures only', 'Futures + Options'])
  assert.deepEqual(REPORTS.futures.sources, ['cftc_cot', 'ice_cot'])
  assert.deepEqual(REPORTS.combined.sources, ['cftc_cot_combined', 'ice_cot'])
  assert.match(legReport('ice_brent', 'combined'), /Futures and Options \(Combined rows\)/)
  assert.match(legReport('nymex_wti', 'futures'), /067651 · Disaggregated Futures Only/)
  assert.equal(LEGS.ice_brent.source, 'ICE')
})

test('weekly position changes use the selected market coverage and report', () => {
  const futures = flows('combined', legs('futures', ALL)).rows.at(-1)!.series.mm
  close(futures.change!.net, -63, 1e-9)
  assert.equal(futures.change!.netContracts, -63000)
  close(flows('combined', legs('futures', BENCHMARK)).rows.at(-1)!.series.mm.change!.net, -60)

  const combined = flows('combined', legs('combined', BENCHMARK))
  const mm = combined.rows.at(-1)!.series.mm
  assert.equal(combined.barrelsPerContract, 1000)
  close(mm.change!.net, -76)
  assert.equal(mm.change!.netContracts, -76000)
  // Long liquidation dominates; new shorts are modest (both reports).
  close(mm.components!.longLiquidation, -62)
  close(mm.components!.newShorts, -14)
  // With ICE WTI (the panel default) the combined fall is −80 mb: the remaining gap is market coverage.
  const withIceWti = flows('combined', legs('combined', ALL)).rows.at(-1)!.series.mm
  close(withIceWti.change!.net, -80)
  close(-withIceWti.components!.longLiquidation / (-withIceWti.components!.longLiquidation - withIceWti.components!.newShorts), 63 / 80, 1e-6)
  // Per market: net falls in both markets.
  const byMarket = combined.rows.at(-1)!.markets
  close(byMarket.wti!.mm.change, -18)
  close(byMarket.brent!.mm.change, -58)
})

test('market coverage selector: four reference values, benchmark default for combined, all markets for futures only', () => {
  assert.deepEqual(COVERAGE_OPTIONS.map(o => o.label), ['WTI + Brent (Benchmark)', 'All Oil Markets'])
  assert.deepEqual(DEFAULT_COVERAGE, { futures: 'all', combined: 'benchmark' })
  assert.deepEqual(coverageLegs('benchmark', ALL), ['nymex_wti', 'ice_brent'])
  assert.deepEqual(coverageLegs('all', ALL), ALL)
  // ICE WTI unavailable: All Oil Markets degrades to the legs that loaded, never invents one.
  assert.deepEqual(coverageLegs('all', ['nymex_wti', 'ice_brent']), ['nymex_wti', 'ice_brent'])
  const change = (report: CotReport, coverage: MarketCoverage) =>
    flows('combined', legs(report, coverageLegs(coverage, ALL))).rows.at(-1)!.series.mm.change!.net
  close(change('futures', 'benchmark'), -60)
  close(change('futures', 'all'), -63)
  close(change('combined', 'benchmark'), -76)
  close(change('combined', 'all'), -80)
  // Net contracts and barrels reported together.
  assert.equal(flows('combined', legs('combined', coverageLegs('benchmark', ALL))).rows.at(-1)!.series.mm.change!.netContracts, -76000)
})

test('managed money and other reportables aggregate separately for each report', () => {
  const build = (report: CotReport) => {
    const input = legs(report, BENCHMARK)
    const w = buildMarket('wti', input)
    const b = buildMarket('brent', input)
    return buildAggregates(alignMarkets(w, b), [...w.legs, ...b.legs]).rows.at(-1)!.values
  }
  const combined = build('combined')
  close(combined.mm.net, 261)
  close(combined.mm_oth.net, 317)
  const futures = build('futures')
  close(futures.mm.net, 160)
  close(futures.mm_oth.net, 197)
})

test('reports are alternatives: a view built from combined legs is not the sum of futures-only and combined', () => {
  const combined = flows('brent', legs('combined', ['ice_brent'])).rows.at(-1)!.series.mm
  const futures = flows('brent', legs('futures', ['ice_brent'])).rows.at(-1)!.series.mm
  close(combined.net, 172)
  close(futures.net, 143)
  // Combined exceeds futures only by the options' delta-adjusted positions only (+29 thousand contracts net), far less
  // than the futures-only net itself: adding the two reports would double count the futures.
  close(combined.net - futures.net, 29)
  assert.ok(combined.net < futures.net * 2)
})

test('missing combined report week: no change is computed across the gap', () => {
  const dates = ['2026-10-13', '2026-10-20', '2026-11-03']  // 27 Oct missing
  const input: CategoryLeg[] = (['nymex_wti', 'ice_brent'] as LegId[]).map(id => ({
    id, contractUnit: UNIT, points: dates.map((d, i) => categoryPoint(cot(d, { managedLong: 200 + 10 * i })))
  }))
  const rows = flows('combined', input).rows
  assert.deepEqual(rows.map(r => r.week), ['2026-10-13', '2026-10-20', '2026-11-03'])
  assert.equal(rows[1].series.mm.change!.netContracts, 20)
  assert.equal(rows[2].series.mm.change, null)
})

test('net level chart: combined legs convert with each report\'s contract unit and stay one report per view', () => {
  const input = BENCHMARK.map(id => ({
    id, contractUnit: UNIT,
    points: Object.entries(SYNTHETIC.combined[id]).map(([date, [ml, ms]]) => ({ date, managedNet: ml - ms, openInterest: 3_000_000, contractUnit: UNIT }))
  }))
  const p = buildPositioning(input, { wti: [], brent: [] }, { now: Date.parse('2026-11-08T00:00:00Z') })
  close(p.stats.combined.latest!.mb, 261)
  close(p.stats.combined.change, -76)
  assert.throws(() => buildPositioning(
    [{
      ...input[0],
      points: [{
        ...input[0].points[0],
        contractUnit: '(CONTRACTS OF 42,000 U.S. GALLONS)'
      }]
    }],
    {
      wti: [],
      brent: []
    }
  ),
    /unreadable contract unit/)
})

test('two releases keep native deltas separate and align only the final with ICE', async () => {
  const { weeklyCot, cotWeeklyChange, reportChange } = await import('../shared/lib/cotChanges.ts')
  const { releaseStatus } = await import('../shared/lib/releaseSchedule.ts')
  const points = ['2026-12-08', '2026-12-14', '2026-12-16'].map((d, i) => cot(d, { managedNet: 100 + i }))
  assert.deepEqual(weeklyCot(points.slice(0, 2)), points.slice(0, 1))
  assert.deepEqual(weeklyCot(points), [points[0], points[2]])
  assert.equal(reportChange(points[1], points[2], 'managedNet'), 1)
  assert.equal(cotWeeklyChange(points[1], points[2], 'managedNet'), null)
  assert.equal(cotWeeklyChange(points[0], points[2], 'managedNet'), 2)
  const wti = buildMarket('wti', [{ id: 'nymex_wti', contractUnit: UNIT, points: points.map(categoryPoint) }])
  const brent = buildMarket('brent', [{ id: 'ice_brent', contractUnit: UNIT, points: [categoryPoint(cot('2026-12-15'))] }])
  assert.equal(wti.rows.at(-1)?.date, '2026-12-16')
  assert.equal(alignMarkets(wti, brent).aligned.at(-1)?.dateGapDays, -1)
  assert.equal(releaseStatus('cftc_cot', '2026-12-08')?.expectedAt, '2026-12-16T20:30:00.000Z')
  assert.equal(releaseStatus('cftc_cot', '2026-12-14')?.expectedAt, '2026-12-18T20:30:00.000Z')
  assert.equal(releaseStatus('cftc_cot', '2026-12-28')?.expectedAt, '2027-01-04T20:30:00.000Z')
  assert.equal(releaseStatus('ice_cot', '2026-12-15')?.expectedAt, '2026-12-28T12:00:00.000Z')
})
