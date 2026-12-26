import { test } from 'node:test'
import assert from 'node:assert/strict'
import { MONTH_CAP, YEAR_CAP, chartPoints, pathLabel, pathShortfall, heatColor, monthTicks, pct, slotLabel, sortRows, windowLabel, windowRows } from '../src/lib/seasonality.ts'
import { loadSeasonality, parseExclude } from '../server/markets/seasonality.ts'
import type { MonthCell, Seasonality, SeasonalWindow, YearRow } from '../src/types/seasonality.ts'

const cell = (year: number, month: number, value: number | null, status: MonthCell['status'] = 'complete'): MonthCell => ({ year, month, value, status })
const row = (year: number, values: Array<number | null>, annual: number | null, path: number[] | null = null): YearRow => ({
  year,
  months: values.map((v, i) => cell(year, i + 1, v, v == null ? 'missing' : 'complete')),
  annual: { year, value: annual, status: annual == null ? 'missing' : 'complete' },
  path, path_complete: path != null, path_reason: null
})

test('heat color: transparent for missing, neutral near zero, saturates at the cap', () => {
  assert.equal(heatColor(null), 'transparent')
  assert.equal(heatColor(0.2), 'rgba(139, 152, 168, 0.12)')
  assert.match(heatColor(3), /^rgba\(55, 211, 154,/)
  assert.match(heatColor(-3), /^rgba\(255, 107, 107,/)
  assert.equal(heatColor(MONTH_CAP), heatColor(MONTH_CAP * 3))           // saturated
  assert.notEqual(heatColor(MONTH_CAP), heatColor(MONTH_CAP, YEAR_CAP))  // the Year column has its own scale
  const alpha = (s: string) => Number(s.split(',').at(-1)!.replace(')', ''))
  assert.ok(alpha(heatColor(10)) > alpha(heatColor(2)))                 // intensity grows with |return|
})

test('pct formats sign and never shows -0.0', () => {
  assert.equal(pct(1.234), '+1.2%')
  assert.equal(pct(-0.04), '0.0%')
  assert.equal(pct(null), '—')
})

test('sorting: by month value with missing values last, and by year', () => {
  const rows = [row(2020, [5, null], 1), row(2021, [-2, 1], null), row(2022, [null, 3], 4)]
  assert.deepEqual(sortRows(rows, { key: 0, desc: true }).map(r => r.year), [2020, 2021, 2022])
  assert.deepEqual(sortRows(rows, { key: 0, desc: false }).map(r => r.year), [2021, 2020, 2022])
  assert.deepEqual(sortRows(rows, { key: 'annual', desc: true }).map(r => r.year), [2022, 2020, 2021])
  assert.deepEqual(sortRows(rows, { key: 'year', desc: false }).map(r => r.year), [2020, 2021, 2022])
})

const slots = ['01-01', '01-02', '02-01']
const win = (key: SeasonalWindow['key'], first: number, last: number, mean: number[] | null): SeasonalWindow => ({
  key, label: key, size: null, available: true, first, last, years: last - first + 1,
  path: { years: [], excluded: [], n: 3, mean, p25: mean && mean.map(v => v - 1), p75: mean && mean.map(v => v + 1) }
})
const data = {
  current_year: 2026, slots,
  windows: [win('5Y', 2021, 2025, [0, 1, 2]), win('ALL', 1985, 2025, [0, 0.5, 1])],
  rows: [row(2026, [], null, [0, 3, null] as unknown as number[]), row(2025, [], 1, [0, -1, -2]), row(2019, [], 1, [0, 2, 4])]
} as unknown as Seasonality

test('window rows keep the current year plus the window years only', () => {
  assert.deepEqual(windowRows(data, data.windows[0]).map(r => r.year), [2026, 2025])
  assert.deepEqual(windowRows(data, data.windows[1]).map(r => r.year), [2026, 2025, 2019])
  assert.equal(windowLabel(data.windows[1]), 'All · 1985–2025')
})

test('chart points carry averages, band, current year, chosen years and comparison per slot', () => {
  const points = chartPoints(data, { averages: ['5Y'], bandKey: '5Y', years: [2019], comparison: [{ key: '5Y', mean: [0, 9, 9] }] })
  assert.equal(points.length, 3)
  assert.deepEqual(points[1], { slot: '01-02', avg_5Y: 1, band: [0, 2], current: 3, y2019: 2, ex_5Y: 9 })
  assert.equal(points[2].current, null) // after data-through: a gap, not a zero
  assert.equal('avg_ALL' in points[0], false)
})

test('slot labels and month ticks', () => {
  assert.equal(slotLabel('11-12'), 'Nov 12')
  assert.deepEqual(monthTicks(slots), ['01-01', '02-01'])
})

test('exclude parameter: years only', () => {
  assert.equal(parseExclude(null), null)
  assert.equal(parseExclude(''), null)
  assert.equal(parseExclude('2020'), 2020)
  assert.equal(parseExclude('20x0'), undefined)
  assert.equal(parseExclude('1820'), undefined)
})

test('loader passes --exclude, caches per input stamp and reports Python errors', async () => {
  const calls: string[][] = []
  const run = async (args: string[]) => {
    calls.push(args)
    return JSON.stringify({ ok: true, data: { n: calls.length } })
  }
  const root = '/nonexistent-root-for-test'
  assert.deepEqual(await loadSeasonality(root, null, run), { n: 1 })
  assert.deepEqual(await loadSeasonality(root, null, run), { n: 1 })            // cached
  assert.deepEqual(await loadSeasonality(root, 2020, run), { n: 2 })
  assert.deepEqual(calls, [['-m', 'backend.markets.pricing.seasonality'], ['-m', 'backend.markets.pricing.seasonality', '--exclude', '2020']])
  const failing = async () => JSON.stringify({ ok: false, status: 500, error: 'boom' })
  await assert.rejects(loadSeasonality(root, 1999, failing), /boom/)
})

test('seasonal-average labels state the years actually averaged, never the window size alone', () => {
  const w = { ...win('5Y', 2021, 2025, [0, 1, 2]), years: 5 }
  w.path = { ...w.path!, n: 4, excluded: [{ year: 2024, reason: 'gap' }] }
  assert.equal(pathLabel(w), '5Y (4 years)')
  assert.equal(pathShortfall(w), '5Y · 2021–2025: 4 of 5 years; 2024 has an incomplete path')
  const full = { ...w, path: { ...w.path, n: 5, excluded: [] } }
  assert.equal(pathLabel(full), '5Y (5 years)')
  assert.equal(pathShortfall(full), null)
  assert.equal(pathLabel(win('ALL', 1985, 2025, [0]), 1), 'All (1 year)')
})

test('unpublished WTI inputs are pending and the next request can recover', async () => {
  const root = '/no-seasonality-inputs'
  const pending = async () => JSON.stringify({ ok: false, status: 503, error: 'Awaiting WTI inputs' })
  await assert.rejects(loadSeasonality(root, null, pending), { status: 503, notPublished: true })
  const ready = async () => JSON.stringify({ ok: true, data: { years: [2025] } })
  assert.deepEqual(await loadSeasonality(root, null, ready), { years: [2025] })
})
