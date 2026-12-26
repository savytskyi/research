import test from 'node:test'
import assert from 'node:assert/strict'
import { fmtLongDate, initialWindow, ivRows, ordinal, rankBadge, rankTier, rrAbsolute, rrRelative, rrRows, signed, trailPoints, windowNote } from '../src/lib/optionsCompass.ts'
import type { CompassRank, CompassTenor, CompassTrailPoint, CompassWindow } from '../src/types/optionsCompass.ts'

const rank = (over: Partial<CompassRank> = {}): CompassRank => ({
  id: 'all', label: 'All history', status: 'ok', rank: 40, percentile: 55, min: 40, max: 60, current: 48, observations: 25,
  required: 20, windowStart: '2026-10-13', start: '2026-10-13', end: '2026-11-11', sessions: null, sessionsSpanned: 22,
  coverage: 0.9, provisional: true, ...over
})
const win = (id: string, ivRank: number | null, rrPercentile: number | null, iv: Partial<CompassRank> = {}): CompassWindow => ({
  id, label: id, iv: rank({ id, ...iv }), rr: rank({ id }),
  current: { ivRank, ivPercentile: ivRank, rrPercentile, rrRank: rrPercentile, quadrant: null }
})
const tenor = (windows: CompassWindow[]): CompassTenor => ({
  days: 30, minDte: 7, maxFlatDays: 10, latest: null, windows, trails: {}, changes: null,
  history: { observations: 3, ivObservations: 3, rrObservations: 3, start: '2026-10-12', end: '2026-10-14' },
  series: ['2026-10-12', '2026-10-13', '2026-10-14'].map((date, i) => ({
    date, runId: i, timestamp: `${date}T15:00:00Z`, atmIv: i === 1 ? null : 40 + i, atmStatus: 'ok', putIv: 42, callIv: 44 + i,
    rr: i === 1 ? null : 2 + i, rrStatus: 'ok', quality: 'good', flags: [], atmLegs: [], rrLegs: []
  }))
})
const trail = (date: string, ivRank: number | null, rrPercentile: number | null): CompassTrailPoint =>
  ({ date, ivRank, ivPercentile: ivRank == null ? null : ivRank + 1, rrPercentile, rrRank: null, quadrant: null })

test('initial window falls back from a warming-up default to a window with a point, never invents one', () => {
  assert.equal(initialWindow(tenor([win('252d', null, null), win('all', 60, 30)]), '252d'), 'all')
  assert.equal(initialWindow(tenor([win('252d', 70, 20), win('all', 60, 30)]), '252d'), '252d')
  assert.equal(initialWindow(tenor([win('252d', null, null), win('all', null, 30)]), '252d'), '252d')
})

test('trail keeps the last N sessions, skips missing ranks, fades older points and marks only the true latest', () => {
  const t = [trail('a', 10, 10), trail('b', null, 20), trail('c', 30, 30), trail('d', 40, 40)]
  const points = trailPoints(t, 3, 'ivRank')
  assert.deepEqual(points.map(p => p.date), ['c', 'd'])  // 'b' has no IV rank: a gap, not a point
  assert.deepEqual(points.map(p => p.latest), [false, true])
  assert.ok(points[0].opacity < points[1].opacity)
  assert.equal(trailPoints(t, 4, 'ivPercentile')[0].y, 11)  // y follows the chosen axis
  // When the latest day itself is unranked, no older point is promoted to "latest".
  assert.ok(trailPoints([...t, trail('e', null, null)], 5, 'ivRank').every(p => !p.latest))
})

test('chart rows keep gaps and keep RR values separate from percentiles', () => {
  const t = tenor([win('all', 60, 30)])
  const iv = ivRows(t, t.windows[0], new Map([['2026-10-14', 33]]))
  assert.deepEqual(iv.map(r => r.atm), [40, null, 42])
  assert.deepEqual(iv.map(r => r.max), [null, 60, 60])  // min/max only inside the window
  assert.equal(iv[2].ovx, 33)
  assert.deepEqual(rrRows(t).map(r => r.rr), [2, null, 4])
})

test('labels', () => {
  assert.equal(signed(2.345, 2, ' vp'), '+2.35 vp')
  assert.equal(signed(-1, 1), '-1.0')
  assert.equal(signed(null), '—')
  assert.match(windowNote(rank({ status: 'insufficient_history', observations: 19, required: 200, coverage: 19 / 252 })), /19 of 200.*8% of sessions/)
  assert.match(windowNote(rank()), /provisional/)
})

test('rank badges come from the actual counts and first usable date, and change tier as history accumulates', () => {
  const insufficient = rankBadge(rank({
    status: 'insufficient_history',
    rank: null,
    percentile: null,
    observations: 19,
    provisional: true,
    tier: 'insufficient'
  }))
  assert.equal(insufficient.label, 'Insufficient data · 19 of 20 observations · Since Oct 13, 2026')
  assert.equal(insufficient.warn, true)
  const provisional = rankBadge(rank({ observations: 20, tier: 'provisional' }))
  assert.equal(provisional.label, 'Provisional rank · 20 observations · Since Oct 13, 2026')
  assert.match(provisional.title, /not a mature comparison/)
  assert.match(rankBadge(rank({ observations: 21, start: '2026-10-14', tier: 'provisional' })).label, /21 observations · Since Oct 14, 2026/)
  assert.equal(rankBadge(rank({ id: '252d', label: '252 sessions', sessions: 252, provisional: false, observations: 230, tier: 'standard' })).label,
    'Standard rank · 252 sessions · 230 observations')
  assert.equal(rankBadge(rank({ id: '504d', sessions: 504, provisional: false, observations: 450, tier: 'extended' })).tier, 'extended')
  // Payload without a tier (published before it existed): derived the same way as the Python rank_tier.
  assert.equal(rankTier(rank({ tier: undefined })), 'provisional')
  assert.equal(rankTier(rank({ tier: undefined, status: 'insufficient_history' })), 'insufficient')
  assert.equal(rankTier(rank({ tier: undefined, provisional: false, sessions: 252 })), 'standard')
  assert.equal(rankTier(rank({ tier: undefined, status: 'no_current_value' })), 'unavailable')
  assert.equal(fmtLongDate('2026-10-13'), 'Oct 13, 2026')
})

test('absolute RR25 follows its sign; relative wording follows the percentile against that sign', () => {
  assert.equal(rrAbsolute(3.26), '+3.3 vol points — calls currently richer')
  assert.equal(rrAbsolute(-1.24), '-1.2 vol points — puts currently richer')
  assert.equal(rrAbsolute(0.01), '+0.0 vol points — calls and puts priced about the same')
  assert.equal(rrAbsolute(null), null)
  // Positive RR at a low percentile: still call-rich in absolute terms, less than usual. Never "put-skewed".
  assert.equal(rrRelative(3.3, 15), '15th — less call-rich than usual')
  assert.equal(rrRelative(3.3, 85), '85th — more call-rich than usual')
  assert.equal(rrRelative(-2, 10), '10th — more put-rich than usual')
  assert.equal(rrRelative(-2, 90), '90th — less put-rich than usual')
  assert.equal(rrRelative(1, 50), '50th — close to its usual level')
  assert.equal(rrRelative(null, 10), '10th — relatively more put-skewed than usual')
  assert.equal(rrRelative(3, null), null)
  assert.deepEqual(
    [
      1,
      2,
      3,
      4,
      11,
      12,
      13,
      21,
      22,
      23,
      100,
      14.6
    ].map(ordinal),
    [
      '1st',
      '2nd',
      '3rd',
      '4th',
      '11th',
      '12th',
      '13th',
      '21st',
      '22nd',
      '23rd',
      '100th',
      '15th'
    ]
  )
})
