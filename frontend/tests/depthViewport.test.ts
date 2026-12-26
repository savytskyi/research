import assert from 'node:assert/strict'
import { gzipSync } from 'node:zlib'
import test from 'node:test'
import { intradayTimeTicks } from '@savytskyi/charts/core/time'
import { unrecordedDepth, viewportLiquidity } from '../src/sections/market-depth/depthViewport.ts'
import { bubbleRadius, clampTime, decodeQuantities, inspect, intensity, transform, type Heatmap } from '@savytskyi/charts/market-depth'

test('wheel anchors and range limits preserve UTC and prices', () => {
  assert.deepEqual(transform([100, 200], .5, .2), [110, 160])
  assert.deepEqual(clampTime([0, 100000], [40000, 200000], 50000), [40000, 90000])
  assert.equal(bubbleRadius(4, 10) ** 2 / bubbleRadius(1, 10) ** 2, 4)
  assert.ok(intensity(.1, 1, true, 1) > intensity(.1, 1, false, 1))
})

test('unrecorded prices are shaded per observed column without covering the recorded range', () => {
  const data = {
    start_ns: 0, end_ns: '15000000000', range_start_ns: 0, range_end_ns: '15000000000', bin_seconds: 5, columns: 3,
    progress: { ready: 1, preparing: 0, unavailable: 0 }, coverage: { ready: [], preparing: [], unavailable: [] },
    rows: 11, low_price: 100, price_step: 1, column_reach: [[0, 103, 105], [2, 90, 200]] as [number, number, number][],
  }
  assert.equal(unrecordedDepth({ ...data, column_reach: [] }), undefined)
  const rects: number[][] = []
  const context = { fillRect: (...box: number[]) => rects.push(box) } as unknown as CanvasRenderingContext2D
  unrecordedDepth(data)!(context, {
    x: stamp => stamp / 100, y: price => (110 - price) * 10, time: [0, 15000], prices: [100, 110],
    area: { left: 0, top: 0, width: 150, height: 100 }, color: token => token,
  })
  // Column 1 has no book and stays unshaded. Column 2 is recorded beyond the axis.
  assert.deepEqual(rects, [[0, 0, 50, 45], [0, 75, 50, 25], [100, 0, 50, 0], [100, 100, 50, 0]])
})

test('crosshair reads numeric channels and explicit gaps', async () => {
  const raw = new Float32Array([0, 0, 7, 0, 3, 0, 0, 0])
  const encoded = gzipSync(Buffer.from(raw.buffer)).toString('base64')
  const values = await decodeQuantities(encoded)
  const data: Heatmap = {
    start_ns: 0, end_ns: '10000000000', range_start_ns: 0, range_end_ns: '10000000000', bin_seconds: 5, columns: 2,
    progress: { ready: 1, preparing: 0, unavailable: 0 }, coverage: { ready: [], preparing: [], unavailable: [] },
    rows: 2, low_price: 99, price_step: 2, channels: ['bid', 'ask'], depth: [[0, '5000000000']],
    trade_points: [[1, 99, 0, 2]], gaps: [['5000000000', '10000000000', 'sequence gap']],
  }
  const bid = inspect(data, values, { x: .2, y: .75 }, [0, 10000])
  assert.equal(bid.price, 99)
  assert.deepEqual(bid.liquidity, [['bid', 7], ['ask', 0]])
  assert.deepEqual(bid.trades, [[1, 99, 0, 2]])
  const gap = inspect(data, values, { x: .75, y: .75 }, [0, 10000])
  assert.equal(gap.gap, 'sequence gap')
  assert.equal(gap.liquidity, undefined)
  assert.equal(viewportLiquidity(bid, false, 'contracts'), 'bid 7 contracts')
  assert.equal(viewportLiquidity(gap, false), 'sequence gap')
  const unobserved = inspect({ ...data, gaps: [] }, values, { x: .75, y: .75 }, [0, 10000])
  assert.equal(viewportLiquidity(unobserved, false), 'No depth observation')
  const ask = inspect(data, values, { x: .2, y: .1 }, [0, 10000])
  assert.equal(viewportLiquidity(ask, false), 'ask 3')
  const empty = inspect(data, new Float32Array(values.length), { x: .2, y: .1 }, [0, 10000])
  assert.equal(viewportLiquidity(empty, false), 'No displayed level in this price bin')
  assert.equal(viewportLiquidity(empty, true), 'Outside recorded depth')
})

test('depth time ticks align to seconds and selected-zone day boundaries without DST drift', () => {
  const at = Date.parse('2026-12-20T14:00:01Z')
  const seconds = intradayTimeTicks(at, at + 12_000, 900, 'America/Chicago')
  assert.equal(seconds[0].label, '20 Dec 08:00:02')
  assert.equal(seconds[1].at - seconds[0].at, 2000)
  const days = intradayTimeTicks(Date.parse('2026-03-06T16:00:00Z'), Date.parse('2026-03-11T16:00:00Z'), 760, 'America/Chicago')
  assert.deepEqual(days.map(tick => tick.label), ['7 Mar', '8 Mar', '9 Mar', '10 Mar', '11 Mar'])
  assert.equal(days[2].at - days[1].at, 23 * 3_600_000)
})
