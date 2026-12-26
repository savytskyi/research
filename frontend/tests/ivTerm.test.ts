import test from 'node:test'
import assert from 'node:assert/strict'
import { dailyRuns, fmtPts, inRange, realizedMarkers, SHAPE_TEXT, shapeBasis, shapeLabel, shapeName, termGaps, termSegments, xOf } from '../src/lib/ivTerm.ts'
import type { IvTermCurve, IvTermPoint, IvTermRun } from '../shared/types/ivTerm.ts'
import { percent } from '../src/lib/numbers.ts'

const point = (expiry: string, dte: number, iv: number | null, extra: Partial<IvTermPoint> = {}): IvTermPoint => ({
  expiry_id: dte * 10, trading_class: 'LO', expiry, kind: 'monthly', weekday: null, future: 'CLZ6', future_con_id: 1, future_expiry: null,
  status: iv == null ? 'no_atm_quote' : 'ok', quality: iv == null ? 'invalid' : 'good', flags: [], atm_iv: iv, dte, ...extra
})

const curve = (key: string, trading_date: string, points: IvTermPoint[]): IvTermCurve => ({
  run_id: 1, trading_date, started_at: `${trading_date}T15:00:00Z`, finished_at: null, status: 'ok', expiries: points.length, weekly_expiries: 0,
  coverage: 'full_chain', first_capture: null, last_capture: null, key, label: key, requested: null, points,
  valid_points: points.filter(p => p.atm_iv != null).length, as_of_start: null, as_of_end: null, constant_maturity: {}
})

test('an expiry without a valid ATM IV splits the line: gaps are never bridged', () => {
  const latest = curve('latest', '2026-11-06', [point('2026-11-09', 3, 52), point('2026-11-10', 4, null), point('2026-11-11', 5, 54),
    point('2026-11-13', 7, 55)])
  const segments = termSegments([latest], 'dte', 90, '2026-11-06')
  assert.deepEqual(segments.map(s => s.points.map(p => p.y)), [[52], [54, 55]])
  assert.deepEqual(segments.map(s => s.first), [true, false])  // one legend entry per curve
  assert.deepEqual(termGaps(latest, 'dte', 90, '2026-11-06').map(p => p.expiry), ['2026-11-10'])
})

test('expired options are not reported as gaps; degraded points stay on the curve', () => {
  const latest = curve('latest', '2026-11-06', [point('2026-11-06', 0.03, null, { status: 'options_expired' }),
    point('2026-11-09', 3, 52, { quality: 'degraded', flags: ['wide_atm_spread'] })])
  assert.equal(termGaps(latest, 'dte', 90, '2026-11-06').length, 0)
  assert.equal(termSegments([latest], 'dte', 90, '2026-11-06')[0].points.length, 1)
})

test('maturity axis: DTE is each curve’s own; date axis aligns expiries by date', () => {
  const p = point('2026-11-17', 11.03, 52.9)
  assert.equal(xOf(p, 'dte'), 11.03)
  assert.equal(xOf(p, 'date'), Date.UTC(2026, 10, 17))
  const latest = curve('latest', '2026-11-06', [point('2026-11-17', 11, 52)])
  const week = curve('-5', '2026-10-30', [point('2026-11-17', 18, 50)])
  const [a, b] = termSegments([latest, week], 'dte', 90, '2026-11-06')
  assert.notEqual(a.points[0].x, b.points[0].x)  // same expiry, different maturity
  const [c, d] = termSegments([latest, week], 'date', 90, '2026-11-06')
  assert.equal(c.points[0].x, d.points[0].x)
  assert.notEqual(a.color, b.color)
})

test('range filters: 0–14 keeps DTE ≤ 14, date axis keeps expiries within range of the latest date', () => {
  const p20 = point('2026-11-26', 20, 50)
  assert.equal(inRange(p20, 'dte', 14, '2026-11-06'), false)
  assert.equal(inRange(p20, 'dte', 30, '2026-11-06'), true)
  assert.equal(inRange(p20, 'date', 14, '2026-11-06'), false)
  assert.equal(inRange(p20, 'date', 30, '2026-11-06'), true)
})

test('percent and vol-point formatting keep units explicit', () => {
  assert.equal(percent(40), '40.0%')
  assert.equal(percent(null), '—')
  assert.equal(fmtPts(1.234), '+1.2 pts')
  assert.equal(fmtPts(-0.5), '−0.5 pts')
  assert.equal(fmtPts(null), '—')
})

test('realized-vol markers sit at n·365/252 calendar days and only when the RV is valid', () => {
  const markers = realizedMarkers({
    rv5: { value: 40, status: 'ok', window: 5 }, rv20: { value: 35, status: 'ok', window: 20 },
    rv60: { value: null, status: 'insufficient_history', window: 60 }
  }, 'dte', '2026-11-06', 180)
  assert.deepEqual(markers.map(m => m.window), [5, 20])
  assert.ok(Math.abs(markers[1].x - 20 * 365 / 252) < 1e-9)
  assert.equal(realizedMarkers({ rv20: { value: 35, status: 'ok', window: 20 } }, 'dte', '2026-11-06', 14).length, 0)
})

test('comparison choices list one daily snapshot per date, newest first', () => {
  const run = (id: number, date: string, daily: boolean): IvTermRun => ({ run_id: id, trading_date: date, started_at: `${date}T15:00:00Z`,
    finished_at: null, status: 'ok', expiries: 6, weekly_expiries: 0, coverage: 'monthly_only', first_capture: null, last_capture: null, daily })
  assert.deepEqual(dailyRuns([run(1, '2026-11-04', true), run(2, '2026-11-05', false), run(3, '2026-11-05', true)]).map(r => r.run_id), [3, 1])
})

test('shape labels: hump names the peak tenor; no regime claim for any slope', () => {
  const base = { status: 'ok', short: 7, long: 90, threshold: 1, peak: null, trough: null, excess: null }
  const humped = { ...base, shape: 'humped' as const, slope: 4.1, peak: 30, excess: 3.2 }
  assert.equal(shapeName(humped), 'Hump-shaped')
  assert.equal(shapeLabel(humped), 'Hump-shaped · front end rising, peak near 30D')
  assert.equal(shapeBasis(humped), '30D +3.2 pts above both 7D and 90D')
  assert.equal(shapeLabel({ ...base, shape: 'upward', slope: 4 }), 'Upward sloping')
  assert.equal(shapeBasis({ ...base, shape: 'upward', slope: 4 }), '90D − 7D = +4.0 pts')
  assert.equal(shapeLabel({ ...base, shape: 'inverted', slope: -5 }), 'Inverted')
  assert.equal(shapeLabel({ ...base, shape: 'flat', slope: 0.3 }), 'Flat')
  assert.equal(shapeBasis({ status: 'insufficient', shape: null, short: 30, long: 30, slope: null }), 'not enough tenors')
  for (const text of Object.values(SHAPE_TEXT)) assert.doesNotMatch(text, /calm|normal/i)
})
