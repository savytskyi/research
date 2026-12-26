import assert from 'node:assert/strict'
import { test } from 'node:test'
import { LiveDepthHistory } from '../server/markets/liveDepth.ts'
import type { LiveDepthReading } from '../shared/lib/liveDepth.ts'

const observation = (time_ms: number, normalized_ofi: number | null): LiveDepthReading => ({
  time_ms, normalized_ofi, realized_volatility_bps: null,
  trades_per_second: null, volume_per_second: null, buy_volume: null, sell_volume: null,
  active_walls: null, oldest_wall_seconds: null, withdrawals: null, reappearances: null, walls: [], wall_changes: [],
})

test('retains five minutes of separate, compact series and replaces duplicate timestamps', () => {
  const history = new LiveDepthHistory()
  for (let time = 0; time <= 310_000; time += 2000) {
    history.record({ first: { diagnostics: observation(time, 0.25) }, second: { diagnostics: observation(time, null) } })
  }
  history.record({ first: { diagnostics: observation(310_000, -0.5) } })
  const points = history.get('first')
  assert.equal(points.length, 151)
  assert.equal(points[0].time_ms, 10_000)
  assert.equal(points.at(-1)?.normalized_ofi, -0.5)
  assert.equal('walls' in points[0], false)
  assert.deepEqual(history.get('second'), [])

  history.record({ first: { diagnostics: observation(2_000, null) } })
  assert.equal(history.get('first').length, 1)
  history.clear()
  assert.deepEqual(history.get('first'), [])
})
