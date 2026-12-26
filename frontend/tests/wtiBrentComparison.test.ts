import assert from 'node:assert/strict'
import { test } from 'node:test'
import { deliveryMonthRows, type Curve, type CurvePoint, type ForwardProduct } from '../src/lib/forwardCurve.ts'
import { calendarRows } from '../src/lib/marketStructure.ts'
import type { CalendarPoint, CalendarSeries } from '../shared/types/marketStructure.ts'

// Market Structure's WTI vs Brent comparison: curves aligned by delivery month (not M+k) and calendar spreads that keep
// each product's own sessions. Nothing is filled or interpolated.

const point = (product: string, tenor: number, month: string, price: number | null): CurvePoint => ({
  tenor, label: `M+${tenor}`, contract_id: `${product}${month}`, local_symbol: `${product}${month}`, con_id: tenor, delivery_month: month,
  expiration_date: '2026-12-01', days_to_expiry: 0, months_to_expiry: tenor, session: '2026-11-13', price, basis: null, fetched_at: null,
  capture: null, revisions: null, settlement: null, settlement_quality: null, settlement_captured_at: null, reason: null,
})
const product = (id: string, points: CurvePoint[], available = true): ForwardProduct => ({
  product: id,
  name: id,
  unit: 'USD/barrel',
  depth: 37,
  core_months: 12,
  max_tenor: 36,
  available,
  reason: null,
  curves: [{
    key: 'latest',
    label: 'Latest',
    target: '2026-11-13',
    available,
    reason: available ? null : 'no session',
    session: available ? '2026-11-13' : null,
    points,
    metrics: null
  } as Curve],
  changes: {},
  coverage: null,
})

test('WTI and Brent curves align by delivery month, not by rank', () => {
  // CL1 delivers Jan 2027 and BZ1 Feb 2027 on the same session: rank 0 is a different month for each.
  const cl = product('CL', [point('CL', 0, '2027-01', 60), point('CL', 1, '2027-02', 59.5), point('CL', 2, '2027-03', 59), point('CL', 3, '2027-04', null)])
  const bz = product('BZ', [point('BZ', 0, '2027-02', 64), point('BZ', 1, '2027-03', 63.6)])
  const rows = deliveryMonthRows(cl, bz)
  // CL lists Apr 2027 without a price: beyond the last priced month, so not drawn.
  assert.deepEqual(rows.map(r => r.month), ['2027-01', '2027-02', '2027-03'])
  assert.deepEqual(rows.map(r => [r.CL, r.BZ]), [[60, undefined], [59.5, 64], [59, 63.6]])
  const gap = deliveryMonthRows(product('CL', [point('CL', 0, '2027-01', 60), point('CL', 1, '2027-02', null), point('CL', 2, '2027-03', 59)]), null)
  assert.deepEqual(gap.map(r => r.CL), [60, null, 59])  // an unpriced month inside the span stays a gap
  assert.equal(rows[1].points.BZ?.tenor, 0)  // BZ1 sits under Feb, next to CL2
  assert.equal(rows[0].label, 'Jan 2027')
})

test('a month neither curve lists keeps its axis slot with no price; an unavailable curve is left out', () => {
  const cl = product('CL', [point('CL', 0, '2027-01', 60), point('CL', 2, '2027-03', 59)])
  const rows = deliveryMonthRows(cl, product('BZ', [], false))
  assert.deepEqual(rows.map(r => [r.month, r.CL, r.BZ]), [['2027-01', 60, undefined], ['2027-02', undefined, undefined], ['2027-03', 59, undefined]])
  assert.deepEqual(deliveryMonthRows(null, null), [])
})

const cp = (date: string, value: number | null, legs: string[], reason: string | null = null): CalendarPoint => ({
  date, value, m1: value == null ? null : 70, far: value == null ? null : 70 - value, legs, localSymbols: legs, conIds: [1, 2],
  expirations: ['2026-11-20', '2026-12-18'], roll: false, rolledFrom: null, reason,
})
const cs = (productId: 'CL' | 'BZ', ranks: 2 | 6 | 12, points: CalendarPoint[]): CalendarSeries => ({
  id: `contract_${productId.toLowerCase()}1_${productId.toLowerCase()}${ranks}_bars`, product: productId, ranks, label: `${productId}1 − ${productId}${ranks}`,
  status: points.length ? 'current' : 'unavailable', firstDate: points[0]?.date ?? null, latestDate: points.at(-1)?.date ?? null,
  sessions: points.filter(p => p.value != null).length, reason: points.length ? null : 'no proven session', note: null, points,
})

test('calendar rows keep each product’s own sessions and gaps for the selected spread', () => {
  const series = [
    cs(
      'CL',
      2,
      [
        cp(
          '2026-08-28',
          0.5,
          [
            'CLV26',
            'CLX26'
          ]
        ),
        cp(
          '2026-08-31',
          null,
          [
            'CLV26',
            'CLX26'
          ],
          'no bar for CLX6'
        ),
        cp(
          '2026-09-01',
          0.6,
          [
            'CLV26',
            'CLX26'
          ]
        )
      ]
    ),
    cs('BZ', 2, [cp('2026-08-31', 0.8, ['BZX26', 'BZZ26']), cp('2026-09-01', 0.7, ['BZX26', 'BZZ26'])]),
    cs('CL', 12, [cp('2026-08-28', 3.1, ['CLV26', 'CLU27'])]),
    cs('BZ', 12, []),
  ]
  const rows = calendarRows(series, 2)
  assert.deepEqual(rows.map(r => [r.date, r.CL, r.BZ]), [['2026-08-28', 0.5, null], ['2026-08-31', null, 0.8], ['2026-09-01', 0.6, 0.7]])
  assert.equal(rows[1].points.CL?.reason, 'no bar for CLX6')  // an unproven CL session stays a gap with its reason
  assert.equal(rows[0].points.BZ, undefined)  // BZ history starts later: no point, never back-filled
  assert.deepEqual(calendarRows(series, 12).map(r => [r.date, r.CL, r.BZ]), [['2026-08-28', 3.1, null]])
  assert.deepEqual(calendarRows(series, 6), [])
})
