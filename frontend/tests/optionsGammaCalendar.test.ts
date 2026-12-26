import test from 'node:test'
import assert from 'node:assert/strict'
import {
  cellValue, daysToExpiry, dominantOf, expiryBars, expiryDayNote, expiryLabel, expiryMarkers, fmtDays, fmtEt, isDiverging, nextMajorExpiry,
  rankedSteps, rowPosition, scaleBound, signed, signedPeak, topExpiries
} from '../src/lib/optionsGammaCalendar.ts'
import type { GammaCalendarColumn, GammaCalendarExpiry, GammaCalendarResponse } from '../shared/types/optionsGamma.ts'

const col = (index: number, date: string, at: string, extra: Partial<GammaCalendarColumn> = {}): GammaCalendarColumn => ({
  index, date, at, anchor: index ? 'eval_time' : 'snapshot', weekday: 'Wed', session: true, weekend: false, holiday: null,
  live_contracts: 2, live_oi_share: 1, expiring: [], within_1d_share: 0, ...extra
})
const exp = (index: number, expiry: string, cls: string, cutoff: string, share: number): GammaCalendarExpiry => ({
  index, contract: 'CLZ6', future_con_id: 1, option_expiry: expiry, trading_class: cls, kind: cls === 'LO' ? 'monthly' : 'weekly_friday',
  monthly: cls === 'LO', cutoff, contracts: 1, open_interest: 100, gross_at_reference: share * 10, share_at_reference: share, in_horizon: true
})

// Rows 99 / 99.5 / 100; columns: snapshot 11-11, 11-12 09:00 ET, 11-13 09:00 ET (LO2 expires 14:30 ET that day).
const data = {
  rows: [99, 99.5, 100],
  columns: [col(0, '2026-11-11', '2026-11-11T13:00:00Z'), col(1, '2026-11-12', '2026-11-12T14:00:00Z'),
    col(2, '2026-11-13', '2026-11-13T14:00:00Z', { expiring: [0] })],
  expiries: [exp(0, '20261113', 'LO2', '2026-11-13T19:30:00Z', 0.25), exp(1, '20261117', 'LO', '2026-11-17T19:30:00Z', 0.75)],
  calls: [[1, 2, 3], [1, 2, 4], [0, 0, 100]], puts: [[3, 2, 1], [4, 2, 1], [0, 0, 1]],
  dominant: [[[1, 0.9, 0, 0.1], null, null], [null, null, null], [null, null, [0, 0.99, 1, 0.01]]],
  comparison: { total: { calls: [[1, 0, 0], [0, 0, 0], [0, 0, 0]], puts: [[0, 0, 2], [0, 0, 0], [0, 0, 0]] },
    oi_change: { calls: [[1, 0, 0], [0, 0, 0], [0, 0, 0]], puts: [[0, 0, 2], [0, 0, 0], [0, 0, 0]] },
    iv_change: { calls: [[0, 0, 0], [0, 0, 0], [0, 0, 0]], puts: [[0, 0, 0], [0, 0, 0], [0, 0, 0]] },
    contract_set: { calls: [[0, 0, 0], [0, 0, 0], [0, 0, 0]], puts: [[0, 0, 0], [0, 0, 0], [0, 0, 0]] } },
  peaks: { signed_a_min: { column: 1, date: '2026-11-12', price: 99, value: -3 }, signed_a_max: { column: 2, date: '2026-11-13', price: 100, value: 99 } },
  expiry_steps: [
    { expiry: 0, date: '2026-11-13', before_column: 2, after_column: 3, before: 10, after: 4, change: -6, expiring_contribution: 5, significant: false },
    { expiry: 1, date: '2026-11-17', before_column: 6, after_column: 7, before: 8, after: 1, change: -7, expiring_contribution: 6, significant: true }]
} as unknown as GammaCalendarResponse

test('sign scenarios: gross adds, A = calls − puts, B mirrors A; absent stays null', () => {
  assert.equal(signed(3, 1, 'gross'), 4)
  assert.equal(signed(3, 1, 'A'), 2)
  assert.equal(signed(3, 1, 'B'), -2)
  assert.equal(signed(null, null, 'A'), null)
  assert.equal(cellValue(data, 'surface', 'A', 0, 0), -2)
  assert.equal(cellValue(data, 'surface', 'gross', 2, 2), 101)
  assert.equal(cellValue(data, 'total', 'A', 0, 2), -2)          // put gamma rose by 2 -> A falls
  assert.equal(isDiverging('surface', 'gross'), false)
  assert.equal(isDiverging('total', 'gross'), true)
})

test('one scale for the whole surface: 99.5th percentile of |value|, clipped cells counted', () => {
  const s = scaleBound(data, 'surface', 'gross')
  assert.equal(s.max, 101)
  assert.ok(s.bound <= s.max)
  assert.equal(scaleBound({ ...data, calls: [[0]], puts: [[0]], rows: [1], columns: [data.columns![0]] } as GammaCalendarResponse, 'surface', 'gross').bound, 0)
})

test('row positions put the highest price at the top and reject prices outside', () => {
  assert.equal(rowPosition([99, 99.5, 100], 100), 0.5)
  assert.equal(rowPosition([99, 99.5, 100], 99), 2.5)
  assert.equal(rowPosition([99, 99.5, 100], 98), null)
  assert.equal(rowPosition([99, 99.5, 100], null), null)
})

test('expiries: time left, markers, dominant contributors, ranking', () => {
  assert.equal(daysToExpiry(data.columns![2], data.expiries![0]), 5.5 / 24)
  assert.equal(fmtDays(5.5 / 24), '5.5 h')
  assert.equal(fmtDays(-1), 'expired')
  assert.equal(expiryLabel(data.expiries![0]), '11-13 LO2 CLZ6')
  assert.deepEqual(expiryMarkers(data).map(m => [m.expiry.trading_class, m.col, m.live]), [['LO2', 2, true]])
  assert.deepEqual(dominantOf(data, 2, 2).map(d => [d.expiry.trading_class, d.share]), [['LO2', 0.99], ['LO', 0.01]])
  assert.deepEqual(dominantOf(data, 1, 1), [])
  assert.deepEqual(topExpiries(data).map(e => e.trading_class), ['LO', 'LO2'])
  assert.deepEqual(rankedSteps(data).map(s => s.expiry), [1, 0])  // significant (monthly) first
})

test('signed peaks: scenario B swaps and negates A extremes', () => {
  assert.deepEqual(signedPeak(data, 'A', 'negative'), data.peaks!.signed_a_min)
  assert.equal(signedPeak(data, 'B', 'negative')!.value, -99)
  assert.equal(signedPeak(data, 'B', 'positive')!.value, 3)
})

test('expiration bars: one bar per date, stacked series, weekly/monthly kept apart, sums preserved', () => {
  const cur = (gross: number, share: number, at = '2026-11-11T13:00:00Z') => ({ calls: gross / 2, puts: gross / 2, gross, share, captured_at: at })
  const e = (index: number, expiry: string, cls: string, contract: string, gross: number, share: number, at?: string) => ({
    ...exp(index, expiry, cls, `${expiry.slice(0, 4)}-${expiry.slice(4, 6)}-${expiry.slice(6)}T19:30:00Z`, share), contract, current: cur(gross, share, at)
  })
  const d = {
    ...data,
    snapshot: { run_id: 38, trading_date: '2026-11-11', captured_at: '2026-11-11T13:25:00Z', first_captured_at: '2026-11-11T13:06:00Z' },
    expiries: [e(0, '20261111', 'WL2', 'CLZ6', 30, 0.03), e(1, '20261117', 'LO', 'CLZ6', 600, 0.6, '2026-11-11T13:20:00Z'),
      e(2, '20261117', 'NL3', 'CLF7', 10, 0.01, '2026-11-11T13:25:00Z'), e(3, '20261216', 'LO', 'CLF7', 360, 0.36)],
    expiry_steps: [{
      expiry: 1,
      date: '2026-11-17',
      before_column: 6,
      after_column: 7,
      before: 900,
      after: 290,
      change: -610,
      expiring_contribution: 600,
      significant: true
    }]
  } as unknown as GammaCalendarResponse
  const bars = expiryBars(d)
  assert.deepEqual(
    bars.map(b => [
      b.date,
      b.gross,
      b.monthly,
      b.weekly
    ]),
    [
      [
        '2026-11-11',
        30,
        false,
        true
      ],
      [
        '2026-11-17',
        610,
        true,
        true
      ],
      [
        '2026-12-16',
        360,
        true,
        false
      ]
    ]
  )
  assert.deepEqual(bars[1].segments.map(s => s.expiry.trading_class), ['LO', 'NL3'])        // monthly first
  assert.deepEqual(bars[1].segments.map(s => s.expiry.contract), ['CLZ6', 'CLF7'])        // futures contributions kept
  assert.equal(bars[1].capturedAt, '2026-11-11T13:25:00Z')
  assert.equal(bars[1].openInterest, 200)
  assert.equal(bars.reduce((t, b) => t + b.gross, 0), 1000)                                 // = the model's current total
  assert.ok(Math.abs(bars.reduce((t, b) => t + (b.share ?? 0), 0) - 1) < 1e-9)
  const next = nextMajorExpiry(d)!
  assert.equal(next.expiry.trading_class, 'LO')
  assert.equal(next.expiry.contract, 'CLZ6')
  assert.equal(next.share, 0.6)
  assert.equal(next.step?.after, 290)                                                     // projected, reported apart
  // Weekly-only selection: the next date's largest series. Nothing live: null.
  const weekly = { ...d, expiries: d.expiries!.filter(x => !x.monthly), expiry_steps: [] } as GammaCalendarResponse
  assert.equal(nextMajorExpiry(weekly)!.expiry.trading_class, 'WL2')
  assert.equal(nextMajorExpiry({ ...d, expiries: [] } as unknown as GammaCalendarResponse), null)
})

test('expiry-day note: 09:00 ET valuation, actual 14:30 ET cut-off, frozen OI/IV or the scenario', () => {
  assert.equal(fmtEt('2026-11-13T19:30:00Z'), '14:30 ET')
  assert.equal(fmtEt('2026-11-13T14:00:00Z'), '09:00 ET')
  assert.equal(fmtEt('2026-10-02T20:00:00Z'), '16:00 ET')
  assert.equal(fmtEt('2026-11-06T16:00:00-05:00'), '16:00 ET')
  const note = expiryDayNote(data, 2)!
  assert.equal(note.items.length, 1)
  assert.equal(note.items[0].hoursLeft, 5.5)
  assert.match(note.text, /model's 09:00 ET valuation/)
  assert.match(note.text, /cut-off 14:30 ET, 5\.5 h left/)
  assert.match(note.text, /change materially before expiration/)
  assert.match(note.text, /frozen at the snapshot unless a volatility scenario/)
  assert.equal(expiryDayNote(data, 1), null)                                              // no expiry that day
  assert.match(expiryDayNote({ ...data, model: { iv_shift: 5 } } as unknown as GammaCalendarResponse, 2)!.text, /IV shifted \+5 vol points/)
  // A column after the cut-off (expired at the valuation) is not annotated.
  const late = { ...data, columns: data.columns!.map((c, i) => i === 2 ? { ...c, at: '2026-11-13T20:00:00Z' } : c) } as GammaCalendarResponse
  assert.equal(expiryDayNote(late, 2), null)
})
