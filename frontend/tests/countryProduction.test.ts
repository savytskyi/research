import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  commonMonth, definitionProblem, monthReading, overlayYears, reported, seasonalRows, seriesId, windowStartMonth, yoyRows, type IntlSeries
} from '../src/lib/countryProduction.ts'

const meta = (iso3: string, extra: Partial<IntlSeries['meta']> = {}) => ({
  id: seriesId(iso3),
  geography: iso3,
  product: 'crude_and_condensate',
  unit: 'kb/d',
  frequency: 'monthly',
  ...extra
})
const months = (start: string, values: Array<number | null>, extra: (i: number) => object = () => ({})) => values.map((value, i) => {
  const y = Number(start.slice(0, 4)), m = Number(start.slice(5, 7)) - 1 + i
  return { date: `${y + Math.floor(m / 12)}-${String(m % 12 + 1).padStart(2, '0')}-01`, value, ...extra(i) }
})

test('only the common definition is accepted', () => {
  assert.equal(definitionProblem({ meta: meta('RUS'), points: [] }, 'RUS'), null)
  assert.match(definitionProblem({ meta: meta('RUS', { product: 'total_liquids' }), points: [] }, 'RUS')!, /definition total_liquids/)
  assert.match(definitionProblem({ meta: meta('RUS', { unit: 'TBPD' }), points: [] }, 'RUS')!, /unit TBPD/)
  assert.match(definitionProblem({ meta: meta('RUS', { frequency: 'annual' }), points: [] }, 'RUS')!, /frequency annual/)
  assert.match(definitionProblem({ meta: meta('BRA'), points: [] }, 'RUS')!, /served monthly_57_1_BRA/)
})

test('reported nulls are dropped, not treated as zero', () => {
  const pts = months('1991-11', [null, null, 9000, 9100])
  assert.deepEqual(reported(pts).map(p => [p.date, p.value]), [['1992-01', 9000], ['1992-02', 9100]])
})

test('seasonal overlay: the latest year and four before, one key per year, unreported months null', () => {
  const pts = months('2021-01', Array.from({ length: 66 }, (_, i) => 100 + i)) // 2021-01 … 2026-06
  const years = overlayYears(pts)
  assert.deepEqual(years, [2026, 2025, 2024, 2023, 2022])
  const rows = seasonalRows(pts, years)
  assert.equal(rows.length, 12)
  assert.deepEqual(rows[0], { month: 'Jan', 2026: 160, 2025: 148, 2024: 136, 2023: 124, 2022: 112 })
  assert.equal(rows[6]['2026'], null) // July 2026 not reported yet
  assert.equal(rows[6]['2025'], 154)
})

test('YoY rows carry the published values and keep months without a base as holes', () => {
  const pts = months('2019-11', [0, 0, 1, 2], i => ({ yoy: i === 3 ? 2 : null, yoy_pct: null }))
  const rows = yoyRows(pts, '2019-12')
  assert.deepEqual(rows.map(r => [r.month, r.kbd, r.pct]), [['2019-12', null, null], ['2020-01', null, null], ['2020-02', 2, null]])
})

test('headline month is the newest one every country reports', () => {
  const a = { meta: meta('USA'), points: months('2026-01', [1, 2, 3, 4, 5, 6]) }
  const b = { meta: meta('VEN'), points: months('2026-01', [1, 2, 3, 4, 5, null]) }
  assert.equal(commonMonth([a, b]), '2026-05')
  assert.equal(commonMonth([a]), '2026-06')
  assert.equal(commonMonth([]), null)
  assert.equal(commonMonth([a, { meta: meta('GUY'), points: months('2020-01', [1]) }]), null)
})

test('month reading returns the published YoY of that month only', () => {
  const pts = months('2026-05', [9716.9, 9582.0], i => ({ yoy: [-101.3, -201.3][i], yoy_pct: [-1.03, -2.06][i] }))
  assert.deepEqual(monthReading(pts, '2026-06'), { month: '2026-06', value: 9582.0, yoy: -201.3, yoyPct: -2.06 })
  assert.equal(monthReading(pts, '2026-07'), null)
  assert.equal(monthReading(pts, null), null)
})

test('window start month is inclusive', () => {
  assert.equal(windowStartMonth('2026-06', 5), '2021-07')
  assert.equal(windowStartMonth('2026-01', 1), '2025-02')
  assert.equal(windowStartMonth('2026-12', 10), '2017-01')
})
