import assert from 'node:assert/strict'
import { test } from 'node:test'
import { changeBand, changeBands, quantile } from '../src/lib/positioningFlows.ts'
import { categoryMarkets, positioningAggregates, positioningFlows, type LegResponses } from '../src/lib/positioningData.ts'
import { alignMarkets, buildMarket, categoryPoint } from '../src/lib/positioningCategories.ts'
import { buildAggregates } from '../src/lib/positioningAggregates.ts'
import { buildFlows } from '../src/lib/positioningFlows.ts'
import { percentileIn, percentileOf, trailingPercentile, trailingSample, windowPercentile, windowStarts } from '../src/lib/specPositioning.ts'
import type { CotPoint } from '../shared/types/data.ts'

// Speculative Oil Positioning performance work: the faster statistics must equal the definitions they replace exactly
// (no approximation), the derived datasets are built once per loaded report, and the charts draw one end label per line.


/** Deterministic pseudo-random numbers (no dependency on Math.random). */
function rng(seed: number) {
  let s = seed >>> 0
  return () => {
    s = (s * 1664525 + 1013904223) >>> 0
    return s / 2 ** 32
  }
}
/** Ascending Tuesday weeks with holes, and values with nulls and repeats (ties matter for "strictly below"). */
function series(n: number, seed: number) {
  const r = rng(seed)
  const weeks: string[] = []
  let t = Date.parse('2011-01-04T00:00:00Z')
  for (let i = 0; i < n; i += 1) {
    weeks.push(new Date(t).toISOString().slice(0, 10))
    t += (r() < 0.05 ? 14 : 7) * 86_400_000
  }
  const values = weeks.map(() => r() < 0.04 ? null : Math.round((r() - 0.5) * 200) / 4)
  return { weeks, values }
}

test('windowPercentile and windowStarts equal trailingPercentile for every week and window', () => {
  for (const seed of [1, 2, 3]) {
    const { weeks, values } = series(700, seed)
    for (const [windowWeeks, min] of [[13, 12], [52, 47], [260, 234], [156, 104]]) {
      const starts = windowStarts(weeks, windowWeeks)
      for (let i = 0; i < weeks.length; i += 1) {
        assert.equal(windowPercentile(values, starts[i], i, min), trailingPercentile(weeks, values, i, windowWeeks, min), `${seed} ${windowWeeks} ${i}`)
      }
    }
  }
})

test('trailingPercentile still equals percentileOf over trailingSample', () => {
  const { weeks, values } = series(400, 7)
  for (let i = 0; i < weeks.length; i += 1) {
    const value = values[i]
    const sample = trailingSample(weeks, values, i, 52)
    const expected = value == null ? null : sample.length >= 47 ? percentileOf(value, sample) : null
    assert.equal(trailingPercentile(weeks, values, i, 52, 47), expected)
  }
})

test('percentileIn equals percentileOf over the same slice', () => {
  const r = rng(11)
  const values = Array.from({ length: 300 }, () => Math.round(r() * 40))
  for (let to = 0; to < values.length; to += 7) for (const from of [0, Math.max(0, to - 155)]) {
    assert.equal(percentileIn(values[to], values, from, to), percentileOf(values[to], values.slice(from, to + 1)))
  }
  assert.equal(percentileIn(1, [], 0, -1), null)
})

test('changeBands equals changeBand for every week (sliding sorted window, same quantiles)', () => {
  for (const seed of [4, 5, 6]) {
    const { weeks, values } = series(900, seed)
    const bands = changeBands(weeks, values)
    weeks.forEach((_, i) => assert.deepEqual(bands[i], changeBand(weeks, values, i), `${seed} ${i}`))
  }
  assert.equal(quantile([3, 1, 2], 0.5), 2)
})

// Three legs with every category, 300 weeks.
function legs(seed: number): LegResponses {
  const r = rng(seed)
  const unit = '(CONTRACTS OF 1,000 BARRELS)'
  const leg = (offsetDays: number) => {
    const points: CotPoint[] = []
    for (let i = 0; i < 300; i += 1) {
      const date = new Date(Date.parse('2020-01-07T00:00:00Z') + (i * 7 + offsetDays) * 86_400_000).toISOString().slice(0, 10)
      const n = () => Math.round(r() * 200_000)
      const [pl, ps, sl, ss, ml, ms, ol, os, sds, mms, ots, nl, ns] = Array.from({ length: 13 }, n)
      const oi = pl + sl + ml + ol + sds + mms + ots + nl
      const oiShort = ps + ss + ms + os + sds + mms + ots + ns
      points.push({
        date,
        value: null,
        openInterest: oi,
        producerLong: pl,
        producerShort: ps + (oi - oiShort),
        swapLong: sl,
        swapShort: ss,
        managedLong: ml,
        managedShort: ms,
        otherLong: ol,
        otherShort: os,
        swapSpread: sds,
        managedSpread: mms,
        otherSpread: ots,
        nonreportableLong: nl,
        nonreportableShort: ns,
        managedNet: ml - ms,
        contractUnit: unit
      } as CotPoint)
    }
    return { meta: { contractUnit: unit }, points } as unknown as NonNullable<LegResponses['nymex_wti']>
  }
  return { nymex_wti: leg(0), ice_wti: leg(0), ice_brent: leg(0) }
}

test('derived datasets: built once per legs object and coverage, equal to building them directly', () => {
  const loaded = legs(21)
  for (const includeIceWti of [false, true]) {
    const inputs = (Object.keys(loaded) as Array<keyof LegResponses>).filter(id => id !== 'ice_wti' || includeIceWti)
      .map(id => ({ id, contractUnit: '(CONTRACTS OF 1,000 BARRELS)', points: loaded[id]!.points.map(categoryPoint) }))
    const wti = buildMarket('wti', inputs), brent = buildMarket('brent', inputs), alignment = alignMarkets(wti, brent)
    const markets = categoryMarkets(loaded, includeIceWti)
    assert.equal(markets.error, null)
    assert.deepEqual(markets.value, { wti, brent, alignment })
    assert.strictEqual(categoryMarkets(loaded, includeIceWti), markets)  // cached, not rebuilt
    assert.deepEqual(positioningAggregates(loaded, includeIceWti).value, buildAggregates(alignment, [...wti.legs, ...brent.legs]))
    for (const view of ['combined', 'wti', 'brent'] as const) {
      const flows = positioningFlows(loaded, includeIceWti, view)
      assert.deepEqual(flows.value, buildFlows(view, wti, brent, alignment))
      assert.strictEqual(positioningFlows(loaded, includeIceWti, view), flows)
    }
  }
  // A new download is a new object: never served an earlier result.
  assert.notStrictEqual(categoryMarkets(legs(21), true), categoryMarkets(loaded, true))
})

test('derived datasets: a failed build is kept as its error message', () => {
  const bad = legs(3)
  bad.ice_brent = {
    ...bad.ice_brent!,
    meta: { contractUnit: 'tonnes' },
    points: bad.ice_brent!.points.map(p => ({
      ...p,
      contractUnit: 'tonnes'
    }))
  } as typeof bad.ice_brent
  const markets = categoryMarkets(bad, false)
  assert.match(markets.error ?? '', /unreadable contract unit/)
  assert.equal(positioningFlows(bad, false, 'combined').error, markets.error)
  assert.equal(positioningAggregates(bad, false).error, markets.error)
})
