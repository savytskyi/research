import test from 'node:test'
import assert from 'node:assert/strict'
import { buildAxis, cellValue, fmtExposure, fmtHeatmapTime, heatColor, maskExpiries, priceRow, scaleBound, slotState, zoneMinutes } from '../src/lib/optionsGammaHeatmap.ts'
import type { GammaSnapshotHeatmapColumn, GammaSnapshotHeatmapResponse } from '../shared/types/optionsGamma.ts'

const column = (run: number, date: string, at: string, extra: Partial<GammaSnapshotHeatmapColumn> = {}): GammaSnapshotHeatmapColumn => ({
  run_id: run, trading_date: date, started_at: at, finished_at: at, first_captured_at: at, last_captured_at: at,
  contract: 'CLZ6', future_con_id: 1, contract_rank: 1, future_price: 100, roll: false, oi_trading_date: '2026-11-04', oi_new: true,
  oi_base: { run_id: 0, oi_trading_date: '2026-11-03', captured_at: at }, no_base_oi: 0, previous: null,
  coverage: { contracts: 10, with_oi: 10, with_gamma: 10, with_exposure: 10, oi_coverage: 1, gamma_coverage: 1, exposure_coverage: 1 },
  gamma_sources: ['IBKR model'], totals: { call: 1, put: 1, gross: 2, signed_proxy: 0, call_oi: 1, put_oi: 1 }, distance_bands: [],
  levels: { largest_call_oi: null, largest_put_oi: null, largest_gross: null }, change: null, implied_move: null, implied_move_expiry: null,
  quotes: [], ...extra
})

// Strikes 90 / 100; columns: Thu 11-05 08:00 ET, Thu 11-05 10:45 ET (same OI session), Fri 11-06 13:30 ET.
const data = {
  symbol: 'CL', status: 'ok', reason: null, mode: 'contract', future: 'CLZ6', unit: 'usd_1pct', units: {}, definitions: {},
  option_expiry: { selection: 'all', expiry: null, trading_class: null, expiry_kind: null }, method_version: 'x', days: 2,
  sessions: [
    { trading_date: '2026-11-05', session: true, holiday: null, columns: [0, 1], expected_windows: [
      { name: 'morning', start: '2026-11-05T13:00:00.000Z', end: '2026-11-05T13:45:00.000Z' },
      { name: 'intraday_1045', start: '2026-11-05T15:45:00.000Z', end: '2026-11-05T16:30:00.000Z' },
      { name: 'post_settlement', start: '2026-11-05T18:30:00.000Z', end: '2026-11-05T19:10:00.000Z' }] },
    { trading_date: '2026-11-06', session: true, holiday: null, columns: [2], expected_windows: [] }],
  columns: [
    column(1, '2026-11-05', '2026-11-05T13:02:00.000Z'),
    column(2, '2026-11-05', '2026-11-05T15:46:00.000Z', { oi_new: false }),
    column(3, '2026-11-06', '2026-11-06T18:31:00.000Z', { oi_base: null })],
  strikes: [90, 100],
  layers: {
    call: [[1e6, 2e6, null], [4e6, 5e6, 6e6]], put: [[3e6, null, null], [1e6, 1e6, 1e6]],
    call_oi: [[10, 20, null], [40, 50, 60]], put_oi: [[30, 0, null], [10, 10, 10]],
    call_oi_change: [[5, 5, null], [1, 1, null]], put_oi_change: [[-2, -2, null], [null, null, null]],
    gross_change: [[null, -1e6, null], [null, 1e6, null]], expiries: [[3, 1, 0], [2, 2, 2]]
  },
  expiries: [{ index: 0, expiry_id: 7, option_expiry: '20261106', trading_class: 'LO1', contract: 'CLZ6' },
    { index: 1, expiry_id: 8, option_expiry: '20261117', trading_class: 'LO', contract: 'CLZ6' }],
  schedule: { timezone: 'America/New_York', interval_hours: 3, windows: [], since: '2026-11-01' }, oi_source: {},
  scenario: {} as GammaSnapshotHeatmapResponse['scenario'], warnings: []
} as GammaSnapshotHeatmapResponse

test('cell values keep missing apart from zero and flag repeated OI sessions', () => {
  assert.deepEqual(cellValue(data, 'gross', 0, 0), { value: 4e6, state: 'ok' })
  assert.deepEqual(cellValue(data, 'signed', 0, 1), { value: 2e6, state: 'ok' })  // put side absent: calls only
  assert.deepEqual(cellValue(data, 'gross', 0, 2), { value: null, state: 'missing' })  // strike not observed
  assert.deepEqual(cellValue(data, 'oi', 0, 1), { value: 20, state: 'ok' })
  assert.deepEqual(cellValue(data, 'oi_change', 0, 0), { value: 3, state: 'ok' })
  assert.equal(cellValue(data, 'oi_change', 0, 1).state, 'no_new_oi')  // same OI session: not a new intraday change
  assert.equal(cellValue(data, 'oi_change', 1, 2).state, 'no_base')
  assert.deepEqual(cellValue(data, 'gamma_change', 1, 1), { value: 1e6, state: 'ok' })
})

test('one global color scale across every snapshot', () => {
  const s = scaleBound(data, 'gross')
  assert.equal(s.max, 7e6)
  assert.ok(s.bound <= s.max && s.bound >= 5e6)
  assert.equal(heatColor(null, s.bound, 'sequential'), null)
  assert.notEqual(heatColor(-1, 1, 'diverging'), heatColor(1, 1, 'diverging'))
  assert.equal(heatColor(0, 1, 'diverging'), heatColor(-0, 1, 'diverging'))  // neutral midpoint
  assert.equal(heatColor(5, 1, 'sequential'), heatColor(1, 1, 'sequential'))  // clipped at the bound
})

test('axis: sessions side by side, snapshots at capture time, gaps and missed slots', () => {
  const axis = buildAxis(data, 3)
  assert.deepEqual(axis.days.map(d => [d.date, d.x0, d.x1]), [['2026-11-05', 0, 0.5], ['2026-11-06', 0.5, 1]])
  assert.deepEqual(axis.span, [7 * 60, 15 * 60])
  const [a, b, c] = axis.cells
  assert.ok(a.x1 <= b.x0 + 1e-9)  // the first snapshot ends where the next one starts
  assert.ok(c.x0 > 0.5)
  assert.deepEqual(axis.missed.map(m => m.name), ['post_settlement'])  // 13:30 slot on 11-05 has no snapshot
  assert.equal(zoneMinutes('2026-11-05T13:02:00.000Z'), 8 * 60 + 2)
})

test('axis: a slot whose window is open is pending, not missed', () => {
  const during = Date.parse('2026-11-05T18:45:00Z')  // 11-05 13:30 ET window (18:30-19:10 UTC) open, no snapshot yet
  const open = buildAxis(data, 3, during)
  assert.deepEqual(open.missed, [])
  assert.deepEqual(open.slots.map(m => [m.name, m.status]), [['post_settlement', 'open']])
  const before = buildAxis(data, 3, Date.parse('2026-11-05T17:00:00Z'))
  assert.deepEqual(before.slots.map(m => m.status), ['upcoming'])
  const after = buildAxis(data, 3, Date.parse('2026-11-05T19:10:00Z'))  // closed at 19:10 without a collection
  assert.deepEqual(after.missed.map(m => m.name), ['post_settlement'])
})

test('slot state: server evidence first, clock transitions applied to a cached response', () => {
  const w = { name: 'intraday_1045', start: '2026-11-11T15:45:00.000Z', end: '2026-11-11T16:30:00.000Z' }
  const at = (t: string) => Date.parse(`2026-11-11T${t}Z`)
  assert.equal(slotState(w, at('15:00:00')), 'upcoming')
  assert.equal(slotState(w, at('15:45:00')), 'open')
  assert.equal(slotState(w, at('16:29:59')), 'open')
  assert.equal(slotState(w, at('16:30:00')), 'missed')
  // the response was computed while the window was open; the clock has moved on since
  assert.equal(slotState({ ...w, status: 'upcoming' }, at('16:00:00')), 'open')
  assert.equal(slotState({ ...w, status: 'open' }, at('16:31:00')), 'missed')
  const tws = { run_id: null, started_at: '2026-11-11T15:46:00Z', status: 'error', error: 'ConnectionError', kind: 'tws' as const }
  assert.equal(slotState({ ...w, status: 'open', attempts: [tws] }, at('16:00:00')), 'open')  // a retry may still come
  assert.equal(slotState({ ...w, status: 'open', attempts: [tws] }, at('16:31:00')), 'failed')
  assert.equal(slotState({ ...w, status: 'running' }, at('16:40:00')), 'running')  // started inside, still collecting
  assert.equal(slotState({ ...w, status: 'completed', run_id: 42 }, at('15:00:00')), 'completed')
  assert.equal(slotState({ ...w, status: 'missed' }, at('17:00:00')), 'missed')  // a recorded miss stays a miss
})

test('price rows follow listed strikes; expiry masks decode', () => {
  assert.equal(priceRow([100, 95, 90], 97.5), 0.5)
  assert.equal(priceRow([100, 90, 80], 85), 1.5)
  assert.equal(priceRow([100, 90], 101), null)
  assert.deepEqual(maskExpiries(data, 3).map(e => e.trading_class), ['LO1', 'LO'])
  assert.deepEqual(maskExpiries(data, 0), [])
})

test('formatting', () => {
  assert.equal(fmtHeatmapTime('2026-11-05T13:02:00.000Z', 'America/New_York'), 'Thu 11-05 08:02 ET')
  assert.equal(fmtHeatmapTime('2026-11-05T13:02:00.000Z', 'America/Chicago', false), '07:02 CT')
  assert.equal(fmtExposure(1.234e9, 'usd_1pct'), '$1.23B /1%')
  assert.equal(fmtExposure(-1500, 'futures_1usd', true), '−1,500 fut /$1')
  assert.equal(fmtExposure(null, 'usd_1pct'), '—')
})
