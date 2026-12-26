import assert from 'node:assert/strict'
import { test } from 'node:test'
import {
  difference, latestChange, movingAverage, seasonalAverage, spreadRows, symlog, symlogTicks, syncAtOrBefore, syncReleasedBy, unsymlog, weeklyChanges, weeklyRows, weeks, windowStart, wpsrRelease
} from '../src/lib/usPhysicalFlows.ts'
import { spreadGaps, structureRows, type StructureInputs } from '../src/lib/wtiStructure.ts'
import type { SeasonalChart } from '../shared/types/inventoryIntel.ts'

const fridays = (start: string, values: Array<number | null>) =>
  values.map((value, i) => ({ date: new Date(Date.parse(`${start}T00:00:00Z`) + i * 7 * 86_400_000).toISOString().slice(0, 10), value }))

test('weeks keep only reported values and convert kb to mb', () => {
  assert.deepEqual(weeks([{ date: '2026-10-23', value: 26970 }, { date: '2026-10-16', value: 27594 }, { date: '2026-10-09', value: null }], 1000),
    [{ date: '2026-10-16', value: 27.594 }, { date: '2026-10-23', value: 26.97 }])
})

test('week-on-week change needs the week exactly seven days earlier', () => {
  const s = weeks(fridays('2026-10-02', [10, null, 12, 15]))
  assert.equal(latestChange(s)!.change, 3)
  assert.equal(latestChange(s.slice(0, 2))!.change, null) // 10-02 → 10-16 skips a missing week
  assert.deepEqual(weeklyChanges(s), [{ date: '2026-10-23', value: 3 }])
})

test('net imports pair the same week only; the 4-week average needs four consecutive weeks', () => {
  const imports = weeks(fridays('2026-09-04', [6, 6.4, 6.2, 6.6, 6.0, 6.8]))
  const exports = weeks(fridays('2026-09-04', [4, 4.2, null, 4.0, 3.6, 4.8]))
  const net = difference(imports, exports)
  assert.deepEqual(net.map(w => w.date), ['2026-09-04', '2026-09-11', '2026-09-25', '2026-10-02', '2026-10-09'])
  assert.ok(Math.abs(net.at(-1)!.value - 2.0) < 1e-9)
  assert.deepEqual(movingAverage(net, 4), []) // the 09-18 gap leaves no complete run of four
  assert.deepEqual(movingAverage(imports, 4).map(w => [w.date, +w.value.toFixed(3)]), [['2026-09-25', 6.3], ['2026-10-02', 6.3], ['2026-10-09', 6.4]])
})

test('weekly rows break the line at a missing week instead of bridging it', () => {
  const rows = weeklyRows({ a: weeks(fridays('2026-01-02', [1, 2, null, 4])) }, '2026-01-01', '2026-12-31')
  assert.deepEqual(rows.map(r => [r.date, r.a ?? null]), [['2026-01-02', 1], ['2026-01-09', 2], ['2026-01-16', null], ['2026-01-23', 4]])
})

test('seasonal averages require every comparison year and map to the actual week ending', () => {
  const chart = { window: 5, rows: [
    { slot: '2026-10-16', label: '', week: 42, current: 27594, current_period: '2026-10-16', previous_year: 1, n: 5, mean: 30000 },
    { slot: '2026-10-23', label: '', week: 43, current: 26970, current_period: '2026-10-23', previous_year: 1, n: 4, mean: 31000 },
    { slot: '2026-10-30', label: '', week: 44, current: null, current_period: null, previous_year: 1, n: 5, mean: 32000 }
  ] } as unknown as SeasonalChart
  assert.deepEqual([...seasonalAverage([chart], 1000)], [['2026-10-16', 30]])
})

test('windows end at the latest date; All starts at the first observation', () => {
  assert.equal(windowStart('2026-10-23', '3Y', '2004-04-09'), '2023-10-23')
  assert.equal(windowStart('2026-10-23', 'All', '2004-04-09'), '2004-04-09')
  assert.equal(wpsrRelease('2026-10-23'), '2026-10-28')
})

test('spread rows keep the archival / IBKR gap as a gap and never mix sources', () => {
  const p = (date: string, value: number | null, extra = {}) => ({ date, value, ...extra })
  const inputs = {
    spot: { points: [p('2024-04-05', 86), p('2024-06-03', 74), p('2024-11-21', 70), p('2024-11-22', 71)] },
    cl1: null, listed: null,
    archival: { points: [p('2024-04-05', 0.81)] },
    bars: { points: [p('2024-11-21', 0.3, { legs: ['CLF25', 'CLG25'] }), p('2024-11-22', 0.35, { legs: ['CLF25', 'CLG25'] })] }
  } as unknown as StructureInputs
  const rows = spreadRows(structureRows(inputs, 'bars'), '2024-01-01', '2024-12-31')
  assert.deepEqual(rows.map(r => [r.date, r.archivalSpread, r.listedSpread]), [
    ['2024-04-05', 0.81, null], ['2024-06-03', null, null], ['2024-11-21', null, 0.3], ['2024-11-22', null, 0.35]])
  assert.deepEqual(spreadGaps(rows).map(g => [g.from, g.to, g.kind]), [['2024-06-03', '2024-06-03', 'no_observation']])
  assert.equal(rows[2].listedSource, 'bars')
})

test('the shared crosshair shows the latest point on or before the hovered date', () => {
  const ticks = [{ value: Date.parse('2026-10-16') }, { value: Date.parse('2026-10-23') }]
  assert.equal(syncAtOrBefore(ticks, { activeLabel: String(Date.parse('2026-10-22')) }), 0)
  assert.equal(syncAtOrBefore(ticks, { activeLabel: String(Date.parse('2026-10-23')) }), 1)
  assert.equal(syncAtOrBefore(ticks, { activeLabel: String(Date.parse('2026-10-01')) }), -1)
})

test('a hovered session shows the latest Cushing week already released, never a later unpublished one', () => {
  const ticks = ['2026-10-09', '2026-10-16', '2026-10-23'].map(d => ({ value: Date.parse(d) }))
  const at = (d: string) => syncReleasedBy(ticks, { activeLabel: String(Date.parse(d)) })
  assert.equal(at('2026-10-26'), 1) // week ending 10-23 is released 10-28; on Monday 10-26 only 10-16 was known
  assert.equal(at('2026-10-27'), 1)
  assert.equal(at('2026-10-28'), 2) // release day: published 10:30 ET, before that session settles
  assert.equal(at('2026-10-23'), 1)
  assert.equal(at('2026-10-13'), -1) // 10-09 is released 10-14
})

test('the signed log axis keeps every spread value and its sign; ticks span the data', () => {
  for (const v of [-58.06, -1.56, -0.09, 0, 0.84, 13.94]) assert.ok(Math.abs(unsymlog(symlog(v)) - v) < 1e-9)
  assert.ok(symlog(-58.06) < symlog(-8.49) && symlog(-8.49) < 0 && symlog(13.94) > symlog(11.55))
  assert.deepEqual(symlogTicks([-58.06, 0.5, 13.94]), [-100, -20, -5, -1, 0, 1, 5, 20])
  assert.deepEqual(symlogTicks([0.3, 1.9]), [0, 1, 5])
  // 10Y window: the p1..p99 band (−2.67..+4.58) gets ~40% of the height instead of 10% on the linear axis
  const share = (symlog(4.58) - symlog(-2.67)) / (symlog(20) - symlog(-100))
  assert.ok(share > 0.35, String(share))
})
