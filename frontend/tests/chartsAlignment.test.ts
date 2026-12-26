// Session-axis alignment of linked candlestick and line charts: the shared coordinate (engine/session-axis.ts), the
// group that distributes it (sync.ts) and, headless on the real WASM engine, that a candle and a line point with the
// same timestamp land on the same pixel column.

import assert from 'node:assert/strict'
import { readFileSync } from 'node:fs'
import { test } from 'node:test'
import { toOhlcvColumns } from '@savytskyi/charts/engine/core/columns'
import { Frame, Kind, LAYER_MAIN, LAYER_OVERLAY } from '@savytskyi/charts/engine/core/protocol'
import { SessionAxis } from '@savytskyi/charts/engine/session-axis'
import { loadEngineSync, newChartCore } from '@savytskyi/charts/engine/wasm'
import { LineComparisonHandle } from '@savytskyi/charts/engine/wasm/chart_wasm'
import { ChartSyncGroup } from '@savytskyi/charts/sync'
import type { OhlcvDataset } from '@savytskyi/charts/core/types'

const DAY = 86_400_000
const D = (s: string) => Date.parse(`${s}T00:00:00Z`)

/** Weekday sessions from 2025-01-02, without the MLK and Presidents' Day holidays and one missing session. */
function sessions(n: number): number[] {
  const skip = new Set([D('2025-01-20'), D('2025-02-17'), D('2025-03-05')])
  const out: number[] = []
  for (let t = D('2025-01-02'); out.length < n; t += DAY) {
    const wd = new Date(t).getUTCDay()
    if (wd !== 0 && wd !== 6 && !skip.has(t)) out.push(t)
  }
  return out
}

test('session axis: sessions at whole positions, other times proportionally between, exact inverse', () => {
  const s = sessions(120)
  const axis = new SessionAxis(s, 'test')
  s.forEach((t, i) => assert.equal(axis.logical(t), i))
  // Friday 2025-01-03 (index 1) → Monday 2025-01-06 (index 2): Saturday is a third of the way.
  assert.equal(axis.logical(D('2025-01-04')), 1 + 1 / 3)
  // The MLK holiday (no session) sits between Friday 17th and Tuesday 21st: one quarter of the way.
  const fri = s.indexOf(D('2025-01-17'))
  assert.equal(axis.logical(D('2025-01-20')), fri + 3 / 4)
  // Strictly increasing and invertible to the millisecond, inside, before and after the sessions.
  const probes = [s[0] - 400 * DAY, s[0] - 1, s[0], s[3] + 12_345, D('2025-01-20'), s[119], s[119] + 1, s[119] + 90 * DAY + 7]
  let previous = -Infinity
  for (const t of probes) {
    const l = axis.logical(t)
    assert.ok(l > previous, 'increasing')
    previous = l
    assert.equal(Math.round(axis.time(l)), t)
    assert.equal(axis.timeAt(axis.coordinate(t)), t, 'engine coordinate round trip')
  }
  assert.ok(axis.unit >= 3 * DAY, 'at least one coordinate unit per ms of the longest gap')
  assert.ok(axis.matches(s) && !axis.matches(s.slice(1)))
  assert.throws(() => new SessionAxis([2, 1], 'x'))
})

test('sync group: one session axis per group (first candlestick wins), none for calendar groups', () => {
  const g = new ChartSyncGroup()
  const a = g.claimAxis('a', [1, 2, 3])
  assert.equal(a?.owner, 'a')
  assert.equal(g.claimAxis('b', [5, 6]), a, 'a second candlestick chart follows dates on the first one\'s axis')
  g.setInset('b', 40)
  assert.equal(g.getSnapshot().inset, 0, 'only the owner sets the inset')
  g.setInset('a', 56)
  assert.equal(g.getSnapshot().inset, 56)
  g.releaseAxis('b')
  assert.equal(g.getSnapshot().axis, a)
  g.releaseAxis('a')
  assert.equal(g.getSnapshot().axis, null)
  assert.equal(new ChartSyncGroup({ spacing: 'calendar' }).claimAxis('a', [1, 2]), null)
})

test('linked candles and lines on a session axis: equal timestamps on equal pixels (WASM, headless)', () => {
  loadEngineSync(readFileSync(new URL(import.meta.resolve('@savytskyi/charts/engine/wasm/chart_wasm_bg.wasm'))))
  const times = sessions(160)
  const close = times.map((_, i) => 70 + Math.sin(i / 9) * 4)
  const bars: OhlcvDataset = {
    kind: 'ohlcv', meta: { id: 'futures:CL:1d', title: 'CL', source: 'Test', unit: 'USD/barrel', frequency: 'daily', timeBasis: 'period' },
    time: times, open: close.map(c => c - 0.3), high: close.map(c => c + 1), low: close.map(c => c - 1), close, volume: close.map(() => 1000),
  }
  const axis = new SessionAxis(times, 'candles')
  const candles = newChartCore()
  const line = new LineComparisonHandle()
  try {
    candles.loadOhlcv(toOhlcvColumns(bars).columns)
    candles.setTextMetrics({ advances: new Float32Array(95).fill(6.2), ascent: 8, descent: 2 })
    candles.resize(900, 400, 1)
    candles.render(LAYER_MAIN)
    // A shared range from a peer (calendar dates, starting on a Sunday) shown exactly by the candles…
    const range = [D('2025-02-02'), D('2025-04-12')] as const
    candles.setVisibleLogical(axis.logical(range[0]), axis.logical(range[1]))
    const main = candles.render(LAYER_MAIN)
    const plotW = main.frameF(Frame.PLOT_W)
    const edges = candles.visibleLogical()!
    assert.ok(Math.abs(axis.time(edges[0]) - range[0]) < 1 && Math.abs(axis.time(edges[1]) - range[1]) < 1, 'exact range')
    // …and by a line chart drawing weekly Friday observations plus daily values on the same axis.
    const fridays = times.filter(t => new Date(t).getUTCDay() === 5)
    const daily = times.filter((_, i) => i % 2 === 0)
    for (const xs of [fridays, daily]) {
      line.add(BigInt64Array.from(xs, t => BigInt(axis.coordinate(t))), Float64Array.from(xs, () => 1), new Uint8Array(xs.length).fill(1), false, true)
    }
    assert.ok(line.set_visible_time(axis.logical(range[0]) * axis.unit, axis.logical(range[1]) * axis.unit))
    // The line chart's plot is as wide as the candles' plot (the group inset pads it): compare pixel columns.
    let compared = 0
    for (const t of [...fridays, ...daily]) {
      const candleX = candles.timeToX(t)
      if (!Number.isFinite(candleX) || candleX < 0 || candleX > plotW) continue
      const lineX = line.fraction_at(axis.coordinate(t)) * plotW
      assert.ok(Math.abs(candleX - lineX) < 1e-6, `${new Date(t).toISOString().slice(0, 10)}: candle ${candleX} vs line ${lineX}`)
      compared++
    }
    assert.ok(compared > 30, `compared ${compared} timestamps`)
    // A crosshair from the line chart at a time without a session (Saturday) is drawn between the bars, at the line's x.
    candles.pointerLeave()
    const saturday = D('2025-03-15')
    candles.setLinkedLogical(axis.logical(saturday))
    const overlay = candles.render(LAYER_OVERLAY)
    const x = overlay.f32[overlay.rec(Kind.CROSSHAIR, 0)]
    assert.ok(Math.abs(x - line.fraction_at(axis.coordinate(saturday)) * plotW) < 1e-3)
    // Calendar spacing would put the same Saturday elsewhere: the alignment is the axis, not a coincidence.
    const calendarX = (saturday - range[0]) / (range[1] - range[0]) * plotW
    assert.ok(Math.abs(calendarX - x) > 5, `calendar ${calendarX} vs session ${x}`)
  } finally {
    candles.free()
    line.free()
  }
})
