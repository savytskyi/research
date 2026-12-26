import test from 'node:test'
import assert from 'node:assert/strict'
import { drillingComparison, monthly, rigChange, shiftMonths, weeklyMonths, monthlyChange } from '../src/lib/drilling.ts'

test('calendar offsets clamp month ends and changes reject missing weeks', () => {
  assert.equal(shiftMonths('2024-05-31', -3), '2024-02-29')
  assert.equal(rigChange([{ date: '2025-01-03', value: 10 }, { date: '2025-01-10', value: 12 }], 'week'), 2)
  assert.equal(rigChange([{ date: '2025-01-03', value: 10 }, { date: '2025-01-24', value: 12 }], 'week'), null)
})
test('monthly means ignore missing values and preserve zero', () => {
  assert.equal(monthly([{ date: '2025-01-03', value: 0 }, { date: '2025-01-10', value: 10 }, { date: '2025-01-17', value: null }]).get('2025-01-01'), 5)
})
function weeks(month: string, value: number) {
  const d = new Date(`${month}-01T00:00:00Z`), result = []
  d.setUTCDate(1 + (5 - d.getUTCDay() + 7) % 7)
  while (d.toISOString().startsWith(month)) {
    result.push({ date: d.toISOString().slice(0, 10), value })
    d.setUTCDate(d.getUTCDate() + 7)
  }
  return result
}

test('lag uses complete months; missing and partial months and zero denominators remain null', () => {
  const rigs = [...weeks('2024-01', 10), ...weeks('2024-04', 0), ...weeks('2025-01', 20), { date: '2025-02-07', value: 30 }]
  const production = [...weeks('2024-01', 100), ...weeks('2024-04', 120), ...weeks('2025-01', 110), { date: '2025-02-07', value: 130 }]
  const result = drillingComparison(rigs, production, [{ date: '2024-04-01', value: 80 }], 3, '2025-02-15')
  assert.equal(result.find(p => p.date === '2024-04-01')?.value, 10)
  assert.equal(result.find(p => p.date === '2024-04-01')?.production, 120)
  assert.equal(result.find(p => p.date === '2024-04-01')?.wti, null)
  assert.equal(result.find(p => p.date === '2024-04-01')?.ratio, null)
  assert.equal(result.find(p => p.date === '2024-02-01')?.ratio, null)
  const january = result.find(p => p.date === '2025-01-01')!
  assert.equal(january.rigGrowth, 100)
  assert.ok(Math.abs(january.productionGrowth! - 10) < 1e-10)
  assert.equal(result.at(-1)?.ratio, null)
  assert.equal(result.at(-1)?.production, null)
})

test('partial MoM matches leading reporting weeks and exposes completeness', () => {
  const points = [...weeks('2025-01', 100), ...weeks('2025-02', 110).slice(0, 2)]
  points[0].value = 10
  points[1].value = 20
  const months = weeklyMonths(points, '2025-02-15')
  assert.equal(months[0].status, 'complete')
  assert.equal(months[1].status, 'partial')
  assert.equal(months[1].reported, 2)
  assert.equal(months[1].expected, 4)
  assert.deepEqual(monthlyChange(months), { change: 95, basis: 'matched leading reporting weeks', reports: 2 })
  assert.equal(monthlyChange(weeklyMonths([...points.slice(0, 2), ...points.slice(3)], '2025-02-15')), null)
})

test('holiday dates retain source labels; nominal week crosses month/year boundaries', () => {
  const points = weeks('2025-11', 10)
  points.at(-1)!.date = '2025-11-26'
  const month = weeklyMonths(points, '2025-12-01')[0]
  assert.equal(month.status, 'complete')
  assert.equal(month.reportingDates.at(-1), '2025-11-26')
  assert.equal(month.reportingSlots.at(-1), '2025-11-28')
  assert.equal(weeklyMonths(points, '2025-11-29')[0].status, 'partial')
  assert.equal(weeklyMonths([{ date: '2025-12-31', value: 10 }], '2026-02-01')[0].date, '2026-01-01')
  const ambiguous = weeklyMonths([...points, { date: '2025-11-28', value: 20 }], '2025-12-01')[0]
  assert.equal(ambiguous.status, 'partial')
  assert.deepEqual(ambiguous.ambiguousSlots, ['2025-11-28'])
  assert.equal(ambiguous.values.at(-1), null)
})

test('full months use all weeks; missing values do not become zero', () => {
  assert.equal(monthlyChange(weeklyMonths([...weeks('2025-01', 10), ...weeks('2025-02', 20)], '2025-03-01'))?.change, 10)
  const points = weeks('2025-02', 0).map((p, i) => ({ ...p, value: i === 2 ? null : p.value }))
  const month = weeklyMonths(points, '2025-03-01')[0]
  assert.equal(month.value, 0)
  assert.equal(month.reported, 3)
  assert.equal(month.status, 'partial')
  assert.equal(monthlyChange([]), null)
})

test('WoW uses the previous holiday report rather than skipping back two reports', () => {
  const points = [{ date: '2025-11-14', value: 90 }, { date: '2025-11-21', value: 100 }, { date: '2025-11-26', value: 105 }]
  assert.equal(rigChange(points, 'week'), 5)
  assert.equal(rigChange([...points, { date: '2025-12-05', value: 108 }], 'week'), 3)
  assert.equal(rigChange([...points, { date: '2025-12-12', value: 108 }], 'week'), null)
  assert.equal(rigChange([{ date: '2025-11-21', value: null }, points[2]], 'week'), null)
})

test('holiday date shifts do not create false chart gaps but missing reports do', async () => {
  const { rigChartPoints } = await import('../src/lib/drilling.ts')
  const points = [{ date: '2025-11-26', value: 105 }, { date: '2025-12-05', value: 108 }]
  assert.equal(rigChartPoints(points).length, 2)
  assert.equal(rigChartPoints([...points, { date: '2025-12-19', value: 110 }])[2].value, null)
})

test('calendar summary changes handle month ends and insufficient history', () => {
  const points = [
    {
      date: '2023-08-31',
      value: 100
    },
    {
      date: '2024-02-29',
      value: 120
    },
    {
      date: '2024-05-31',
      value: 130
    },
    {
      date: '2024-08-30',
      value: 140
    }
  ]
  assert.equal(rigChange(points, 3), null) // May 31 is after the May 30 target.
  assert.equal(rigChange(points, 6), 20)
  assert.equal(rigChange(points, 12), null) // No report on/before Aug 30, 2023.
  assert.equal(rigChange([...points.slice(0, -1), { date: '2024-08-31', value: 140 }], 3), 10)
})

test('calendar changes tolerate a holiday report seven days before the target', () => {
  assert.equal(rigChange([{ date: '2026-07-02', value: 440 }, { date: '2026-10-09', value: 462 }], 3), 22)
  assert.equal(rigChange([{ date: '2026-06-26', value: 440 }, { date: '2026-10-09', value: 462 }], 3), null)
})

test('daily price comparison rejects partial months and internal download gaps', () => {
  const rigs = weeks('2025-01', 10)
  const daily = []
  for (let d = 1; d <= 31; d++) {
    const date = `2025-01-${String(d).padStart(2, '0')}`
    if (![0, 6].includes(new Date(`${date}T00:00:00Z`).getUTCDay())) daily.push({ date, value: 80 })
  }
  assert.equal(drillingComparison(rigs, [], daily, 0, '2025-02-01')[0].wti, 80)
  assert.equal(drillingComparison(rigs, [], daily, 0, '2025-01-31')[0].wti, null)
  assert.equal(drillingComparison(rigs, [], daily.filter(p => p.date < '2025-01-10' || p.date > '2025-01-20'), 0, '2025-02-01')[0].wti, null)
})
