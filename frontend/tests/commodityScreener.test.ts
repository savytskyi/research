import assert from 'node:assert/strict'
import { test } from 'node:test'
import { dailyReturns, positionHistory, trailingReturns } from '../server/markets/commodityScreener.ts'
import type { DailyBarRow } from '../server/charts/chartBars.ts'

function bar(session_date: string, contract_id: string, delivery_month: string, expiration_date: string, close: number): DailyBarRow {
  return { session_date, contract_id, delivery_month, expiration_date, close, open: null, high: null, low: null, volume: null }
}

function front(rows: DailyBarRow[], missingSessions: string[] = []) {
  return {
    bars: rows.map(row => ({ t: row.session_date + 'T00:00:00Z', contract: row.contract_id,
      c: row.close!, o: row.open, h: row.high, l: row.low, v: row.volume })),
    missingSessions
  }
}

test('roll-day returns use the new contract’s prior close and a missing session breaks the history', () => {
  const rows = [
    bar('2026-10-19', 'CLX26', '2026-11', '2026-10-20', 104),
    bar('2026-10-20', 'CLX26', '2026-11', '2026-10-20', 105),
    bar('2026-10-20', 'CLZ26', '2026-12', '2026-11-20', 100),
    bar('2026-10-21', 'CLZ26', '2026-12', '2026-11-20', 101),
    bar('2026-10-23', 'CLZ26', '2026-12', '2026-11-20', 104),
    bar('2026-10-26', 'CLZ26', '2026-12', '2026-11-20', 105),
  ]
  const { daily } = dailyReturns(front([rows[0], rows[1], ...rows.slice(3)], ['2026-10-22']), rows)
  assert.deepEqual(daily.map(([date]) => date), ['2026-10-20', '2026-10-21', '2026-10-26'])
  assert.ok(Math.abs(daily[1][1] - 1) < 1e-8)
  assert.deepEqual(trailingReturns(daily, '2026-10-26'), [daily[2]])
})

test('managed money ranks require enough weekly data and preserve missing observations', () => {
  const rows = Array.from({ length: 106 }, (_, i) => ({
    date: new Date(Date.UTC(2023, 0, 3 + i * 7)).toISOString().slice(0, 10),
    net: i * 100, oi: 10_000, share: i,
  }))
  const reports = positionHistory(rows, true)
  assert.equal(reports[102].rank, null)
  assert.ok(reports[103].rank! > 98)
  assert.equal(positionHistory([...rows, { date: '2025-01-21', net: null, oi: 10_000, share: null }], false).at(-1)?.rank, null)
})
