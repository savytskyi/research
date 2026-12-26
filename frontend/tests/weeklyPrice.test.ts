import assert from 'node:assert/strict'
import { test } from 'node:test'
import { gasReportMoves } from '../server/energy/naturalGas.ts'
import type { MarketEvent } from '../shared/types/events.ts'
import { buildResponse, buildWeek, loadWeeklyPrice, frontSeries, isoDay, weekMondays, type DailyRow, type IntradayRow } from '../server/markets/weeklyPrice.ts'
import { coverageText, mondayOf, sessionDateOf } from '../shared/lib/weeklyPrice.ts'

const CLZ = { contract_id: 'CLZ26', delivery_month: '2026-12', expiration_date: '2026-11-20' }
const CLF = { contract_id: 'CLF27', delivery_month: '2027-01', expiration_date: '2026-12-21' }

function bar(t: string, close: number, c = CLZ, extra: Partial<IntradayRow> = {}): IntradayRow {
  return { bar_time: t, ...c, open: close, high: close + 0.2, low: close - 0.3, close, volume: 100, ...extra }
}
function day(session: string, close: number, c = CLZ): DailyRow {
  return { session_date: session, ...c, open: close, high: close + 1, low: close - 1, close, volume: 1000 }
}

test('session dates roll at 18:00 New York; Sunday evening belongs to Monday', () => {
  assert.equal(sessionDateOf('2026-11-15T23:00:00Z'), '2026-11-16') // Sun 18:00 EST
  assert.equal(sessionDateOf('2026-11-16T22:45:00Z'), '2026-11-16') // Mon 17:45
  assert.equal(sessionDateOf('2026-11-16T23:00:00Z'), '2026-11-17')
  assert.equal(mondayOf('2026-11-22'), '2026-11-16') // Sunday -> the week just ended
  assert.equal(isoDay('20261120'), '2026-11-20')
})

test('this/last week: Saturday still shows the week just ended, Sunday evening starts the new one', () => {
  assert.deepEqual(weekMondays(new Date('2026-11-21T15:00:00Z')), { today: '2026-11-21', thisMonday: '2026-11-16', lastMonday: '2026-11-09' })
  assert.equal(weekMondays(new Date('2026-11-22T23:30:00Z')).thisMonday, '2026-11-23')
})

test('one front-contract series: next month bars at the same time are never interleaved; roll at expiry', () => {
  const rows = [
    bar('2026-11-20T15:00:00Z', 60.0), bar('2026-11-20T15:00:00Z', 61.5, CLF), // both trade: CLZ is front
    bar('2026-11-20T19:15:00Z', 60.4), bar('2026-11-20T19:45:00Z', 61.9, CLF), // CLZ stops 14:30 ET -> CLF
    bar('2026-11-23T15:00:00Z', 62.0, CLF), bar('2026-11-23T15:00:00Z', 62.0, { ...CLZ }), // expired CLZ ignored
  ]
  const series = frontSeries(rows)
  assert.deepEqual(series.map(b => [b.contract, b.c]), [['CLZ26', 60.0], ['CLZ26', 60.4], ['CLF27', 61.9], ['CLF27', 62.0]])
})

test('a missing front bar is a gap, not a switch to the next contract (no flip-flop roll)', () => {
  const rows = [
    bar('2026-11-17T23:00:00Z', 61.0, CLF), // session 11-18 opens: only CLF traded in the first 15 min
    bar('2026-11-17T23:15:00Z', 60.0), bar('2026-11-17T23:15:00Z', 61.1, CLF),
  ]
  assert.deepEqual(frontSeries(rows).map(b => [b.t.slice(11, 16), b.contract]), [['23:15', 'CLZ26']])
})

test('week with a roll: marker, high/low across both, change vs the new contract\'s own previous close', () => {
  const intraday = [bar('2026-11-16T15:00:00Z', 60), bar('2026-11-20T19:15:00Z', 58), bar('2026-11-20T19:45:00Z', 61, CLF)]
  const daily = [day('2026-11-13', 59), day('2026-11-13', 60.5, CLF), day('2026-11-16', 60)]
  const w = buildWeek('2026-11-16', intraday, daily, '2026-11-20')!
  assert.equal(w.basis, 'intraday')
  assert.deepEqual(w.roll, { from: 'CLZ26', to: 'CLF27', at: '2026-11-20T19:45:00.000Z' })
  assert.equal(w.high?.contract, 'CLF27')
  assert.equal(w.low?.price, 57.7)
  assert.deepEqual(w.previousClose, { price: 60.5, session: '2026-11-13', contract: 'CLF27' })
  assert.ok(Math.abs(w.change! - 0.5) < 1e-9)
  assert.equal(w.changeBasis, 'latest') // 11-20 not settled/stored yet
  assert.deepEqual(w.contracts.map(c => c.contract), ['CLZ26', 'CLF27'])
})

test('a completed session compares settlement with settlement, not its last post-settle trade', () => {
  const intraday = [bar('2026-11-13T19:15:00Z', 88.46), bar('2026-11-13T21:45:00Z', 88.93)]
  const daily = [day('2026-11-06', 88.0), day('2026-11-13', 88.56)]
  const w = buildWeek('2026-11-09', intraday, daily, '2026-11-16')!
  assert.equal(w.latest?.price, 88.93)
  assert.equal(w.changeBasis, 'settlement')
  assert.deepEqual(w.sessionClose, { price: 88.56, session: '2026-11-13', contract: 'CLZ26' })
  assert.ok(Math.abs(w.change! - (88.56 - 88.0)) < 1e-9)
})

test('a session without 15-min bars is a listed gap, never filled with the daily close', () => {
  const intraday = [bar('2026-11-17T15:00:00Z', 60)]
  const daily = [day('2026-11-13', 59), day('2026-11-16', 58), day('2026-11-17', 60)]
  const w = buildWeek('2026-11-16', intraday, daily, '2026-11-17')!
  assert.equal(w.bars.length, 1)
  assert.deepEqual(w.sessions.map(s => [s.session, s.basis]), [['2026-11-16', 'daily'], ['2026-11-17', 'intraday']])
  assert.match(coverageText(w), /1 of 2 sessions with 15-min bars · no intraday bars for Mon 11-16/)
})

test('daily fallback is labelled and uses the front contract only, one close per session', () => {
  const daily = [day('2026-11-09', 59), day('2026-11-09', 58.1, CLF), day('2026-11-10', 59.5), day('2026-11-06', 57)]
  const w = buildWeek('2026-11-09', [], daily, '2026-11-17')!
  assert.equal(w.basis, 'daily')
  assert.deepEqual(w.bars.map(b => [b.session, b.contract, b.c]), [['2026-11-09', 'CLZ26', 59], ['2026-11-10', 'CLZ26', 59.5]])
  assert.match(w.notes[0], /not intraday/)
  assert.match(coverageText(w), /^Daily closes only/)
  assert.equal(w.previousClose?.session, '2026-11-06')
})

test('no same-contract previous close: no weekly change and a note (another contract is never substituted)', () => {
  const w = buildWeek('2026-11-16', [bar('2026-11-16T15:00:00Z', 60)], [day('2026-11-13', 61, CLF)], '2026-11-16')!
  assert.equal(w.previousClose, null)
  assert.equal(w.change, null)
  assert.ok(w.notes.some(n => n.includes('No stored close of CLZ26')))
})

test('empty week -> null; dataThrough is the end of the newest bar', () => {
  const r = buildResponse('BZ', [bar('2026-11-16T15:00:00Z', 60)], [], new Date('2026-11-16T16:00:00Z'))
  assert.equal(r.lastWeek, null)
  assert.equal(r.dataThrough, '2026-11-16T15:15:00.000Z')
  assert.equal(r.thisWeek?.bars.length, 1)
})

test('gas storage reactions use adjacent bars and the same listed contract for both closes', () => {
  const expiry = { contract_id: 'NGZ26', delivery_month: '2026-12', expiration_date: '2026-11-25' }
  const next = { contract_id: 'NGF27', delivery_month: '2027-01', expiration_date: '2026-12-29' }
  const event = { scheduled_at: '2026-11-25T17:00:00Z', reference_period: '2026-11-20' } as MarketEvent
  const days = [day('2026-11-24', 3, expiry), day('2026-11-25', 3.25, expiry), day('2026-11-25', 4, next)]
  const before = bar('2026-11-25T16:45:00Z', 3, expiry)
  const after = bar('2026-11-25T17:00:00Z', 3.125, expiry)
  const moves = gasReportMoves([event], [before, after], days)
  assert.deepEqual(moves, [{
    date: '2026-11-20', dailyContract: 'NGZ26', intradayContract: 'NGZ26', closeChange: 0.25, change15m: 0.125
  }])
  assert.equal(gasReportMoves([event], [before, { ...after, ...next }], days)[0].change15m, null)
  assert.equal(gasReportMoves([event], [before, after], [day('2026-11-24', 4, next), ...days.slice(1)])[0].closeChange, null)
  assert.deepEqual(gasReportMoves([{ ...event, released_basis: 'seen_before_schedule' }], [before, after], days), [])
})

test('weekly coverage includes sessions missing from both daily and intraday bars', async () => {
  const data = {
    intraday: [bar('2026-11-16T15:00:00Z', 60), bar('2026-11-18T15:00:00Z', 61)],
    daily: [day('2026-11-16', 60), day('2026-11-18', 61)],
    missingSessions: ['2026-11-10', '2026-11-17']
  }
  const result = await loadWeeklyPrice('.', 'CL', new Date('2026-11-18T16:00:00Z'),
    async () => JSON.stringify({ ok: true, data }))
  assert.equal(coverageText(result.thisWeek!), '2 of 3 sessions with 15-min bars · no intraday bars for Tue 11-17')
})

test('daily rolls use the trade date and zero prior closes have no percentage change', () => {
  const daily = [day('2026-11-13', 0, CLF), day('2026-11-16', 60), day('2026-11-17', 61, CLF)]
  const week = buildWeek('2026-11-16', [], daily, '2026-11-17')!
  assert.equal(week.change, 61)
  assert.equal(week.changePct, null)
  assert.ok(week.notes.some(note => note.includes('2026-11-17') && !note.includes('expired')))
})
