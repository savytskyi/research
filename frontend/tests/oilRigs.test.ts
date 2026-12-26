import assert from 'node:assert/strict'
import { test } from 'node:test'
import { buildOilRigs, observations, weekChange, type RigInput } from '../src/lib/oilRigs.ts'

// Weekly Fridays as /api/rigs returns them (date + oil rigs).
const fridays = (start: string, values: Array<number | null>): RigInput[] =>
  values.map((oil, i) => ({ date: new Date(Date.parse(`${start}T00:00:00Z`) + i * 7 * 86_400_000).toISOString().slice(0, 10), oil }))
const NOW = Date.parse('2026-10-29T12:00:00Z')

test('changes subtract the report exactly n weeks earlier', () => {
  const points = fridays('2025-10-24', Array.from({ length: 53 }, (_, i) => 500 - i))
  const rigs = buildOilRigs(points, NOW)
  assert.deepEqual(rigs.latest, { date: '2026-10-23', rigs: 448 })
  assert.deepEqual(rigs.changes.map(c => [c.weeks, c.prior?.date, c.change]), [
    [4, '2026-09-25', -4], [13, '2026-07-24', -13], [52, '2025-10-24', -52]
  ])
})

test('a holiday-shifted release pairs with the nearest report within tolerance', () => {
  const series = observations([
    { date: '2025-11-21', oil: 400 }, { date: '2025-11-26', oil: 410 }, { date: '2025-12-05', oil: 405 },
    { date: '2025-12-12', oil: 407 }, { date: '2025-12-19', oil: 409 }, { date: '2025-12-23', oil: 412 }
  ])
  // Tue 23 Dec − 28 days = Tue 25 Nov: Wed 26 Nov is one day away, Fri 21 Nov four days.
  assert.deepEqual(weekChange(series, 4), { weeks: 4, prior: { date: '2025-11-26', rigs: 410 }, change: 2 })
})

test('a missing prior report leaves the change empty instead of borrowing a neighbour', () => {
  // Latest 2026-03-13; the 4-week-prior slot (2026-02-13) is missing and its neighbours are seven days away.
  const points = fridays('2026-01-02', [500, 499, 498, 497, 496, 495, null, 488, 486, 484, 482])
  const rigs = buildOilRigs(points, NOW)
  assert.equal(rigs.changes[0].prior, null)
  assert.equal(rigs.changes[0].change, null)
  assert.equal(rigs.changes[2].change, null)
})

test('the chart starts in 2023 while changes use earlier history', () => {
  const points = fridays('2022-01-07', Array.from({ length: 60 }, (_, i) => 300 + i))
  const rigs = buildOilRigs(points, NOW)
  assert.equal(rigs.first, '2022-01-07')
  assert.ok(rigs.rows.every(r => r.date >= '2023-01-01'))
  assert.equal(rigs.rows[0].date, '2023-01-06')
  assert.equal(rigs.changes[2].prior?.date, '2022-02-25')
  assert.equal(rigs.changes[2].change, 52)
})

test('gaps longer than ten days break the line', () => {
  const rigs = buildOilRigs([{ date: '2026-01-02', oil: 410 }, { date: '2026-01-23', oil: 405 }], NOW)
  assert.deepEqual(rigs.rows, [{ date: '2026-01-02', rigs: 410 }, { date: '2026-01-09', rigs: null }, { date: '2026-01-23', rigs: 405 }])
})

test('release status flags an overdue report', () => {
  assert.equal(buildOilRigs([{ date: '2026-10-23', oil: 460 }], NOW).status?.state, 'current')
  assert.equal(buildOilRigs([{ date: '2026-10-09', oil: 462 }], NOW).status?.state, 'overdue')
})
