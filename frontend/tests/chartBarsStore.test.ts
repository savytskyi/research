import test from 'node:test'
import assert from 'node:assert/strict'
import { loadFuturesBars, loadFuturesCurve } from '../server/charts/chartBars.ts'

// The futures charts read ibkr.duckdb through `python -m pricing.chart_bars_rows` (never the legacy options SQLite).
const fake = (data: unknown, seen: string[][] = []) => async (args: string[]) => {
  seen.push(args)
  return JSON.stringify({ ok: true, data })
}

test('daily bars come from the DuckDB bar query', async () => {
  const seen: string[][] = []
  const rows = [
    {
      session_date: '2026-11-18',
      contract_id: 'CLZ6',
      delivery_month: '202612',
      expiration_date: '2026-11-19',
      open: 69,
      high: 70,
      low: 68,
      close: 69.5,
      volume: 900,
      revisions: 0
    },
    {
      session_date: '2026-12-03',
      contract_id: 'CLF7',
      delivery_month: '202701',
      expiration_date: '2026-12-18',
      open: 70,
      high: 71,
      low: 69,
      close: 70.5,
      volume: 1000,
      revisions: 0
    },
    {
      session_date: '2026-12-04',
      contract_id: 'CLF7',
      delivery_month: '202701',
      expiration_date: '2026-12-18',
      open: 70.5,
      high: 72,
      low: 70,
      close: 71.5,
      volume: 1200,
      revisions: 1
    },
  ]
  const bars = rows.slice(1).map(row => ({
    t: row.session_date + 'T00:00:00.000Z', contract: row.contract_id, c: row.close,
    o: row.open, h: row.high, l: row.low, v: row.volume
  }))
  const report = await loadFuturesBars('/repo', 'CL', '1d', fake({
    bars, holidayGaps: ['2026-11-26'], missingSessions: [], missingFrontBars: [],
    revisedBars: 1, coverageStart: '2026-12-03'
  }, seen))
  assert.deepEqual(seen, [['-m', 'backend.markets.pricing.chart_bars_rows', 'front', 'CL']])
  assert.equal(report.error, null)
  assert.equal(report.bars.length, 2)
  assert.deepEqual(report.quality.holidayGaps, ['2026-11-26'])
  assert.equal(report.bars.at(-1)!.c, 71.5)
})

test('an empty store is an empty chart, not an error', async () => {
  const bars = await loadFuturesBars('/repo', 'CL', '15m', fake([]))
  assert.equal(bars.error, null)
  assert.deepEqual(bars.bars, [])
  const curve = await loadFuturesCurve('/repo', 'CL', fake([]))
  assert.equal(curve.error, null)
  assert.deepEqual(curve.snapshots, [])
})

test('a failed query is reported in the response', async () => {
  const failing = async () => JSON.stringify({ ok: false, status: 500, error: 'StorageUnavailable: disk not mounted' })
  const curve = await loadFuturesCurve('/repo', 'CL', failing)
  assert.match(curve.error!, /Futures curve unavailable: StorageUnavailable: disk not mounted/)
})

test('an outright COMEX contract uses its conId and remains a dated chart without roll markers', async () => {
  const calls: string[][] = []
  const data = [
    { session_date: '2026-12-02', contract_id: 'HGZ26', open: 5, high: 6, low: 4, close: 5.0005, volume: 10 }
  ]
  const result = await loadFuturesBars('/repo', 'HG', '1d', fake(data, calls), '12345678')
  assert.deepEqual(calls, [['-m', 'backend.markets.pricing.chart_bars_rows', 'daily', 'HG', '12345678']])
  assert.equal(result.quality.singleContract, true)
  assert.equal(result.name, 'HGZ26')
  assert.equal(result.unit, 'USD/lb')
  assert.equal(result.bars[0].c, 5.0005)
  assert.deepEqual(result.rolls, [])
})

test('new curves retain units and show a gap for a known unexpired month with no close', async () => {
  const result = await loadFuturesCurve('/repo', 'GC', fake([
    { session_date: '2026-11-24', delivery_month: '2026-12', contract_id: 'GCZ26', expiration_date: '2026-12-29', close: 4200.10, volume: 150 },
    { session_date: '2026-11-24', delivery_month: '2027-01', contract_id: 'GCF27', expiration_date: '2027-01-27', close: 4220, volume: 20 },
    { session_date: '2026-12-01', delivery_month: '2026-12', contract_id: 'GCZ26', expiration_date: '2026-12-29', close: null, volume: 165 },
    { session_date: '2026-12-01', delivery_month: '2027-01', contract_id: 'GCF27', expiration_date: '2027-01-27', close: 4223, volume: null }
  ]))
  assert.equal(result.unit, 'USD/troy oz')
  assert.deepEqual(result.months, ['2026-12', '2027-01'])
  assert.deepEqual(result.snapshots.map(snapshot => snapshot.points.length), [1, 2])
  assert.match(result.notes.join(' '), /can be the exchange settlement/)
  assert.match(result.notes.join(' '), /No close in the latest session/)
})


test('a sparse expiry session does not roll an unverified metal series at its last print', async () => {
  const row = (bar_time: string, contract_id: string, expiration_date: string) => ({
    bar_time, contract_id, expiration_date, delivery_month: '2026-12', open: 5, high: 6, low: 4, close: 5, volume: 8
  })
  const hg = await loadFuturesBars('/repo', 'HG', '15m', fake([
    row('2026-12-29T15:00:00Z', 'HGZ26', '2026-12-29'),
    row('2026-12-29T16:00:00Z', 'HGF27', '2027-01-27'),
    row('2026-12-30T15:00:00Z', 'HGF27', '2027-01-27')
  ]))
  assert.deepEqual(hg.bars.map(bar => bar.t), ['2026-12-29T15:00:00.000Z', '2026-12-30T15:00:00.000Z'])
  assert.deepEqual(hg.rolls, [{ t: '2026-12-30T15:00:00.000Z', from: 'HGZ26', to: 'HGF27' }])
  assert.equal(hg.quality.frontVerified, false)
})
