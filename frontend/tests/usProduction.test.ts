import assert from 'node:assert/strict'
import { test } from 'node:test'
import { latestWeek, monthlyProduction, weeklyProduction, withMonths, yearAgo } from '../src/lib/usProduction.ts'
import { weeklyRows, weeks } from '../src/lib/usPhysicalFlows.ts'

const fridays = (start: string, values: Array<number | null>) =>
  values.map((value, i) => ({ date: new Date(Date.parse(`${start}T00:00:00Z`) + i * 7 * 86_400_000).toISOString().slice(0, 10), value }))

test('year-ago growth compares the week ending exactly 52 weeks (364 days) earlier', () => {
  const series = weeks(fridays('2025-01-03', Array.from({ length: 53 }, (_, i) => 13000 + i * 10)))
  const growth = yearAgo(series)
  assert.equal(growth.length, 1)
  assert.deepEqual(growth[0], { date: '2026-01-02', value: 13520, base: 13000, abs: 520, pct: 4 })
})

test('year-ago growth is absent when that week is missing, never taken from a neighbour', () => {
  const values: Array<number | null> = Array.from({ length: 54 }, () => 13000)
  values[1] = null // 2025-01-10 missing → 2026-01-09 has no base
  const growth = yearAgo(weeks(fridays('2025-01-03', values)))
  assert.deepEqual(growth.map(g => g.date), ['2026-01-02'])
})

test('weekly production: 4-week average needs four consecutive weeks; growth uses the averages', () => {
  const values: Array<number | null> = Array.from({ length: 60 }, (_, i) => 13000 + (i % 4) * 4) // average 13006
  values[30] = null
  const { weekly, average, growth } = weeklyProduction(fridays('2025-01-03', values))
  assert.equal(weekly.length, 59)
  assert.equal(average[0].date, '2025-01-24')
  assert.equal(average[0].value, 13006)
  const broken = ['2025-08-01', '2025-08-08', '2025-08-15', '2025-08-22'] // windows containing the missing 2025-08-01
  assert.ok(broken.every(d => !average.some(a => a.date === d)))
  assert.ok(growth.every(g => g.abs === 0 && g.pct === 0))
  // year-ago bases that are missing averages produce no growth either
  assert.ok(!growth.some(g => ['2026-07-31', '2026-08-07', '2026-08-14', '2026-08-21'].includes(g.date)))
})

test('percent growth is null against a zero base', () => {
  const growth = yearAgo([{ date: '2025-01-03', value: 0 }, { date: '2026-01-02', value: 5 }])
  assert.equal(growth[0].abs, 5)
  assert.equal(growth[0].pct, null)
})

test('monthly series keeps the published YoY and drops unreported months', () => {
  const months = monthlyProduction([
    { date: '2026-07-01', value: 13948, yoy: 224, yoy_pct: 1.632, first_seen_at: '2026-10-18T05:04:38+00:00' },
    { date: '2026-06-01', value: null, yoy: null },
    { date: '2025-07-01', value: 13724, yoy: null, yoy_pct: null }
  ])
  assert.deepEqual(months.map(m => [m.date, m.value, m.yoy, m.yoyPct]), [['2025-07-01', 13724, null, null], ['2026-07-01', 13948, 224, 1.632]])
  assert.equal(months[1].firstSeen, '2026-10-18T05:04:38+00:00')
})

test('monthly values step across the weeks ending in their month; unpublished months stay empty', () => {
  const rows = weeklyRows({ weekly: weeks(fridays('2026-07-24', [1, 2, 3, 4, 5])) }, '2026-01-01', '2026-12-31')
  const months = monthlyProduction([{ date: '2026-07-01', value: 13948 }])
  const out = withMonths(rows, months, m => m.value)
  assert.deepEqual(
    out.map(r => [
      r.date,
      r.monthly
    ]),
    [
      [
        '2026-07-24',
        13948
      ],
      [
        '2026-07-31',
        13948
      ],
      [
        '2026-08-07',
        null
      ],
      [
        '2026-08-14',
        null
      ],
      [
        '2026-08-21',
        null
      ]
    ]
  )
})

test('latest week change needs the week exactly seven days earlier', () => {
  assert.equal(latestWeek(weeks(fridays('2026-10-09', [13679, 13269, 13992])))!.change, 723)
  assert.equal(latestWeek(weeks([{ date: '2026-10-09', value: 1 }, { date: '2026-10-23', value: 2 }]))!.change, null)
  assert.equal(latestWeek([]), null)
})
