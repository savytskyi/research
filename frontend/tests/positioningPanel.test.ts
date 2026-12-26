import assert from 'node:assert/strict'
import { test } from 'node:test'
import { alignMarkets, buildMarket, categoryPoint, type CategoryLeg } from '../src/lib/positioningCategories.ts'
import { buildFlows, flowCommentary } from '../src/lib/positioningFlows.ts'
import {
  basketFreshness, basketLegs, basketName, buildPositioning, combinedIceUpdated, COT_OVERVIEW_PATH, COVERAGE_OPTIONS, DEFAULT_COVERAGE, legSource, notionalChange,
  POSITIONING_ANCHOR, positioningLink, readPanelState, VIEWS, writePanelState,
  type CotReport, type LegId, type PositioningRow
} from '../src/lib/specPositioning.ts'
import type { CotPoint } from '../shared/types/data.ts'

// These tests pin the positioning basket names, URL state, the 3 Nov 2026 reconciliation,
// the notional split and the per-leg freshness mapping.


test('positioning links open the panel on the COT overview', () => {
  assert.equal(COT_OVERVIEW_PATH, '/cot')
  assert.equal(POSITIONING_ANCHOR, 'speculative-oil-positioning')
  assert.equal(positioningLink('futures'), '/cot#speculative-oil-positioning')
  assert.equal(positioningLink('combined'), '/cot?report=combined#speculative-oil-positioning')
})

test('baskets: Benchmark and All Oil Markets in both report modes; the split selector names no basket', () => {
  assert.deepEqual(COVERAGE_OPTIONS.map(o => o.label), ['WTI + Brent (Benchmark)', 'All Oil Markets'])
  assert.deepEqual(VIEWS.map(v => v.label), ['Whole basket', 'WTI only', 'Brent only'])
  // Coverage takes no report argument: the same legs in both report modes, only the report type changes.
  assert.deepEqual(basketLegs('benchmark', 'combined'), ['nymex_wti', 'ice_brent'])
  assert.deepEqual(basketLegs('all', 'combined'), ['nymex_wti', 'ice_wti', 'ice_brent'])
  assert.deepEqual(basketLegs('benchmark', 'wti'), ['nymex_wti'])
  assert.deepEqual(basketLegs('all', 'wti'), ['nymex_wti', 'ice_wti'])
  assert.deepEqual(basketLegs('all', 'brent'), ['ice_brent'])
  assert.equal(basketName('benchmark', 'combined').full, 'WTI + Brent (Benchmark) · NYMEX WTI + ICE Brent')
  assert.equal(basketName('all', 'combined').full, 'All Oil Markets · NYMEX WTI + ICE WTI + ICE Brent')
  assert.equal(basketName('all', 'wti').full, 'WTI only · NYMEX WTI + ICE WTI')
  // A leg that failed to load is not named.
  assert.equal(basketName('all', 'combined', ['nymex_wti', 'ice_brent']).legs, 'NYMEX WTI + ICE Brent')
})

test('URL state: defaults per report, omitted from the URL; changing the report resets coverage to its default', () => {
  assert.deepEqual(DEFAULT_COVERAGE, { futures: 'all', combined: 'benchmark' })
  assert.deepEqual(readPanelState(new URLSearchParams('')), { report: 'futures', coverage: 'all', view: 'combined', mode: 'level' })
  assert.deepEqual(readPanelState(new URLSearchParams('report=combined')), { report: 'combined', coverage: 'benchmark', view: 'combined', mode: 'level' })
  assert.deepEqual(readPanelState(new URLSearchParams('report=combined&coverage=all&market=wti&chart=change')),
    { report: 'combined', coverage: 'all', view: 'wti', mode: 'change' })
  assert.equal(readPanelState(new URLSearchParams('coverage=bogus&market=x')).coverage, 'all')

  const base = new URLSearchParams('h=tactical')  // Market Pulse's own parameter survives
  const combined = writePanelState(base, readPanelState(base), { report: 'combined' })
  assert.equal(combined.toString(), 'h=tactical&report=combined')
  const all = writePanelState(combined, readPanelState(combined), { coverage: 'all' })
  assert.equal(all.toString(), 'h=tactical&report=combined&coverage=all')
  const back = writePanelState(all, readPanelState(all), { report: 'futures' })
  assert.equal(back.toString(), 'h=tactical')  // futures default (all) is omitted
  const split = writePanelState(back, readPanelState(back), { view: 'brent', mode: 'change' })
  assert.deepEqual(readPanelState(split), { report: 'futures', coverage: 'all', view: 'brent', mode: 'change' })
})

// Invented long and short counts for two weekly reports (contracts of 1,000 bbl).
const UNIT = '(CONTRACTS OF 1,000 BARRELS)'
type Week = [mmLong: number, mmShort: number, othLong: number, othShort: number]
const SYNTHETIC: Record<CotReport, Record<LegId, Record<string, Week>>> = {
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
const cot = (date: string, [ml, ms, ol, os]: Week): CotPoint => ({
  date, value: null, openInterest: 3_000_000, producerLong: 300, producerShort: 450, producerNet: -150,
  swapLong: 150, swapShort: 50, swapNet: 100, swapSpread: 20,
  managedLong: ml, managedShort: ms, managedNet: ml - ms, managedSpread: 100,
  otherLong: ol, otherShort: os, otherNet: ol - os, otherSpread: 90,
  nonreportableLong: 50, nonreportableShort: 90, managedNetPctOi: null, managedNetChange: null, managedNetZ3y: null, contractUnit: UNIT
} as CotPoint)
function flows(report: CotReport, ids: LegId[]) {
  const legs: CategoryLeg[] = ids.map(id => ({
    id,
    contractUnit: UNIT,
    points: Object.entries(SYNTHETIC[report][id]).map(([d, w]) => categoryPoint(cot(
      d,
      w
    )))
  }))
  const w = buildMarket('wti', legs), b = buildMarket('brent', legs)
  return buildFlows('combined', w, b, alignMarkets(w, b))
}
const close = (a: number | null | undefined, b: number, eps = 5e-4) => assert.ok(a != null && Math.abs(a - b) < eps, `${a} ≈ ${b}`)

test('position changes reconcile across market selections and split into long and short changes', () => {
  close(flows('futures', basketLegs('benchmark', 'combined')).rows.at(-1)!.series.mm.change!.net, -60)
  close(flows('futures', basketLegs('all', 'combined')).rows.at(-1)!.series.mm.change!.net, -63)
  close(flows('combined', basketLegs('all', 'combined')).rows.at(-1)!.series.mm.change!.net, -80)

  const f = flows('combined', basketLegs('benchmark', 'combined'))
  const row = f.rows.at(-1)!
  const mm = row.series.mm
  close(mm.change!.net, -76)
  assert.equal(mm.change!.netContracts, -76000)
  close(mm.change!.long, -62)   // falling reported longs
  close(mm.change!.short, 14)    // rising reported shorts (lowers net)
  close(mm.net, 261)
  close(row.series.oth.change!.net, 83)
  close(row.series.mm_oth.change!.net, 7)
  // MM, OTH and MM + OTH stay separate and add up; spreads and non-reportables are not in any of them.
  close(row.series.mm_oth.change!.net, mm.change!.net + row.series.oth.change!.net, 1e-9)

  const text = flowCommentary(f.rows, f.rows.length - 1, 'mm', basketName('benchmark', 'combined').label, d => d, 'combined').join(' ')
  assert.match(text, /Managed money \(WTI \+ Brent \(Benchmark\)\) reduced their net position by 76\.0 mb \(−76,000 contracts\)/)
  assert.match(
    text,
    /falling reported longs \(consistent with long liquidation, not proven\): falling longs −62\.0 mb \(82%\), rising shorts −14\.0 mb \(18%\)/
  )
  assert.match(text, /delta-adjusted futures equivalents/)
  // The all-markets share (79%) belongs to its own basket and never appears in the benchmark summary.
  assert.doesNotMatch(text, /79%/)
  const allText = flowCommentary(flows('combined', basketLegs('all', 'combined')).rows, 1, 'mm', 'All Oil Markets', d => d, 'combined').join(' ')
  assert.match(allText, /\(79%\)/)
  // Futures-only wording has no option-delta caveat and no "not proven" qualifier.
  const futuresText = flowCommentary(flows('futures', basketLegs('benchmark', 'combined')).rows, 1, 'mm', 'x', d => d, 'futures').join(' ')
  assert.doesNotMatch(futuresText, /delta|not proven/)
})

test('notional change: position effect + price effect reconcile exactly with the mark-to-market total', () => {
  // Synthetic net barrels and spot prices for two consecutive weeks.
  const row = (week: string, wti: [number, number], brent: [number, number]): PositioningRow => ({
    week,
    date: week,
    release: null,
    mb: (wti[0] + brent[0]) / 1e6,
    usdBn: (wti[0] * wti[1] + brent[0] * brent[1]) / 1e9,
    pctOi: null,
    missing: [],
    legs: [
      {
        id: 'nymex_wti',
        date: week,
        barrels: wti[0],
        price: wti[1],
        priceDate: week
      },
      {
        id: 'ice_brent',
        date: week,
        barrels: brent[0],
        price: brent[1],
        priceDate: week
      }
    ]
  })
  const before = row('2026-10-27', [107_000_000, 116.0], [230_000_000, 118.0])
  const after = row('2026-11-03', [89_000_000, 102.0], [172_000_000, 106.0])
  const n = notionalChange(before, after)!
  close(n.total, after.usdBn! - before.usdBn!, 1e-9)
  close(n.position + n.price, n.total, 1e-12)
  close(n.position, ((89_000_000 - 107_000_000) * 116 + (172_000_000 - 230_000_000) * 118) / 1e9, 1e-9)
  close(n.price, (89_000_000 * (102 - 116) + 172_000_000 * (106 - 118)) / 1e9, 1e-9)
  assert.deepEqual(n.legs.map(l => l.priceDate), [['2026-10-27', '2026-11-03'], ['2026-10-27', '2026-11-03']])
  // A missing price or leg means no decomposition rather than a partial one.
  assert.equal(notionalChange(before, { ...after, legs: [after.legs![0]] }), null)
  assert.equal(notionalChange({ ...before, legs: [{ ...before.legs![0], price: null }, before.legs![1]] }, after), null)
  assert.equal(notionalChange(null, after), null)

  // buildPositioning exposes the same split on its stats.
  const pts = (net: [number, number]) => [
    {
      date: '2026-10-27',
      managedNet: net[0],
      openInterest: 1e6
    },
    {
      date: '2026-11-03',
      managedNet: net[1],
      openInterest: 1e6
    }
  ]
  const p = buildPositioning([
    { id: 'nymex_wti', contractUnit: UNIT, points: pts([107_000, 89_000]) },
    { id: 'ice_brent', contractUnit: UNIT, points: pts([230_000, 172_000]) }
  ], {
    wti: [
      {
        date: '2026-10-27',
        value: 116
      },
      {
        date: '2026-11-03',
        value: 102
      }
    ],
    brent: [
      {
        date: '2026-10-27',
        value: 118
      },
      {
        date: '2026-11-03',
        value: 106
      }
    ]
  }, { now: Date.parse('2026-11-05') })
  const s = p.stats.combined
  close(s.notional!.total, s.changeUsd!, 1e-9)
  close(s.notional!.position, n.position, 1e-9)
  close(s.notional!.price, n.price, 1e-9)
  close(s.change!, -76, 1e-9)
})

test('freshness: each leg maps to its own collector; missing or older legs and absent runs are named', () => {
  assert.deepEqual((['nymex_wti', 'ice_wti', 'ice_brent'] as LegId[]).map(id => legSource(id, 'futures')), ['cftc_cot', 'cftc_cot', 'ice_cot'])
  assert.deepEqual(
    ([
      'nymex_wti',
      'ice_wti',
      'ice_brent'
    ] as LegId[]).map(id => legSource(
      id,
      'combined'
    )),
    [
      'cftc_cot_combined',
      'cftc_cot_combined',
      'ice_cot'
    ]
  )
  const sources = {
    cftc_cot_combined: {
      last_updated: '2026-11-14T12:34:38+00:00',
      publication: { next_expected: '2026-11-16T20:30:00+00:00' },
      collection: { last_success: '2026-11-14T12:34:38+00:00' }
    },
    ice_cot: { last_updated: '2026-11-06T22:00:24+00:00', publication: { next_expected: '2026-11-13T18:30:00+00:00' }, collection: { last_success: null } }
  }
  const legs = {
    nymex_wti: { points: [{ date: '2026-11-03', availableDate: '2026-11-16', reportFirstSeenDate: '2026-11-14', downloadedAt: '2026-11-14T12:34:50+00:00' }] },
    ice_brent: { points: [{ date: '2026-10-27', availableDate: '2026-10-31' }] }
  }
  const { rows, notes } = basketFreshness(['nymex_wti', 'ice_brent'], 'combined', legs, sources)
  assert.deepEqual(rows[0], {
    id: 'nymex_wti', source: 'cftc_cot_combined', positions: '2026-11-03', firstCollected: '2026-11-14', downloadedAt: '2026-11-14T12:34:50+00:00',
    lastSuccess: '2026-11-14T12:34:38+00:00', nextExpected: '2026-11-16T20:30:00+00:00'
  })
  assert.equal(rows[1].downloadedAt, null)  // not in the data: unknown, never estimated
  assert.ok(notes.some(n => /ICE Brent positions are as of 2026-10-27, older than 2026-11-03/.test(n)))
  assert.ok(notes.some(n => /ICE Brent: no successful run of its collector \(ice_cot\)/.test(n)))
  const missing = basketFreshness(['nymex_wti', 'ice_wti'], 'combined', legs, sources)
  assert.ok(missing.notes.some(n => /ICE WTI: not loaded/.test(n)))
  // Registry not loaded yet: no claims about collector runs.
  assert.ok(!basketFreshness(['nymex_wti'], 'combined', legs, undefined).notes.some(n => /collector/.test(n)))
})

test('ICE Brent combined freshness: Updated is the combined rows\' own first-seen download, not the futures-only file', () => {
  const legs = {
    nymex_wti: { points: [{ date: '2026-11-03', downloadedAt: '2026-11-14T12:34:50+00:00' }] },
    ice_brent: { points: [
        {
          date: '2026-10-27',
          downloadedAt: '2026-11-14T12:35:13+00:00'
        },
        {
          date: '2026-11-03',
          downloadedAt: '2026-11-14T12:35:13+00:00'
        }
      ] }
  }
  assert.equal(combinedIceUpdated(['ice_brent'], 'combined', legs), '2026-11-14T12:35:13+00:00')
  assert.equal(combinedIceUpdated(['ice_brent'], 'futures', legs), undefined)  // futures only: ice_cot's own record applies
  assert.equal(combinedIceUpdated(['nymex_wti', 'ice_brent'], 'combined', legs), undefined)  // primary is cftc_cot_combined
  assert.equal(combinedIceUpdated(['ice_brent'], 'combined', { ice_brent: { points: [{ date: '2026-11-03' }] } }), undefined)  // unknown: never estimated
})
