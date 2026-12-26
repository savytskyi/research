import assert from 'node:assert/strict'
import test from 'node:test'
import { calendarPercentiles, calendarReturns } from '../shared/lib/stats.ts'

function weekdays(start: string, end: string, value: (date: string, index: number) => number | null) {
  const points = []
  for (let day = new Date(`${start}T00:00:00Z`); day <= new Date(`${end}T00:00:00Z`); day.setUTCDate(day.getUTCDate() + 1)) {
    if (day.getUTCDay() === 0 || day.getUTCDay() === 6) continue
    const date = day.toISOString().slice(0, 10)
    points.push({ date, value: value(date, points.length) })
  }
  return points
}

test('12M return compares with the same calendar date a year earlier, not 252 rows back', () => {
  const points = weekdays('2025-01-01', '2026-10-06', (date) => date === '2025-10-06' ? 50 : 60)
  const latest = calendarReturns(points, 12).at(-1)!
  assert.equal(latest.date, '2026-10-06')
  assert.ok(Math.abs(latest.value! - 20) < 1e-9)
})

test('holiday rows anchor to the previous valid close instead of returning null', () => {
  // 2025-12-25 is a null weekday holiday; 2026-12-25 return must use 2025-12-24.
  const points = weekdays('2025-01-01', '2026-12-28', (date) => date === '2025-12-25' ? null : date === '2025-12-24' ? 40 : 80)
  const row = calendarReturns(points, 12).find((point) => point.date === '2026-12-25')!
  assert.equal(row.value, 100)
})

test('a data gap longer than a week does not silently stretch the horizon', () => {
  const points = weekdays('2025-01-01', '2026-06-30', (date) => date >= '2025-05-01' && date <= '2025-06-30' ? null : 10)
  const row = calendarReturns(points, 12).find((point) => point.date === '2026-06-15')!
  assert.equal(row.value, null)
})

test('rolling percentile needs a year of history and uses a 5-year calendar window', () => {
  const points = weekdays('2020-01-01', '2026-01-02', (_date, index) => index)
  const output = calendarPercentiles(points, 5)
  assert.equal(output.find((point) => point.date === '2020-06-01')!.value, null)
  const latest = output.at(-1)!
  assert.ok(latest.value! > 99.9)
})
