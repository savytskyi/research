import assert from 'node:assert/strict'
import test from 'node:test'
import { duration, estimateRun, summarizeProgress, type ProgressRun } from '../shared/lib/syncProgress.ts'

const now = new Date('2026-10-24T05:00:00Z')

function run(tier: string, steps: ProgressRun['steps'], extra: Partial<ProgressRun> = {}): ProgressRun {
  return { tier, description: '', focused: false, pid: 1, started_at: '2026-10-24T04:50:00Z', finished_at: null,
    updated_at: '2026-10-24T05:00:00Z', alive: true, steps, ...extra }
}

const slow = run('slow', [
  { step: 'a.py', status: 'ok', expected_seconds: 100, started_at: '2026-10-24T04:50:00Z', duration_seconds: 120, rows: { datasets: 2, new_rows: 30 } },
  { step: 'skip.py', status: 'skipped', expected_seconds: null },
  { step: 'b.py', status: 'running', expected_seconds: 600, started_at: '2026-10-24T04:55:00Z' },
  { step: 'c.py', status: 'pending', expected_seconds: 300 },
  { step: 'd.py', status: 'pending', expected_seconds: null }
])

test('percent and ETA weight steps by their previous durations', () => {
  const estimate = estimateRun(slow, now)
  // done 120 s + running 300 s elapsed; left: 300 s of b, 300 s of c, d at the median 300 s.
  assert.equal(estimate.remainingSeconds, 900)
  assert.equal(Math.round(estimate.percent), Math.round(420 / 1320 * 100))
  assert.equal(estimate.done, 2)
  assert.equal(estimate.total, 5)
  assert.equal(estimate.current?.step, 'b.py')
  assert.equal(estimate.unknown, 1)
  assert.equal(estimate.newRows, 30)
  assert.equal(estimate.eta.toISOString(), '2026-10-24T05:15:00.000Z')
  assert.equal(estimate.overrun, false)
})

test('a step slower than last time leaves no negative remainder and flags the ETA', () => {
  const late = estimateRun(slow, new Date('2026-10-24T05:10:00Z'))
  assert.equal(late.remainingSeconds, 600)
  assert.equal(late.overrun, true)
})

test('the sync finishes with its slowest parallel tier; dead runs are interrupted', () => {
  const fast = run('fast', [{ step: 'x.py', status: 'pending', expected_seconds: 60 }])
  const dead = run('daily', [], { alive: false })
  const done = run('done', [], { alive: false, finished_at: '2026-10-24T04:59:00Z' })
  const summary = summarizeProgress({ now: now.toISOString(), runs: [fast, slow, dead, done] }, now)
  assert.deepEqual(summary.active.map((item) => item.run.tier), ['slow', 'fast'])
  assert.equal(summary.remainingSeconds, 900)
  assert.deepEqual(summary.interrupted.map((item) => item.tier), ['daily'])
  assert.equal(summarizeProgress(null).active.length, 0)
})

test('durations read as hours, minutes or seconds', () => {
  assert.equal(duration(45), '45s')
  assert.equal(duration(312), '5m 12s')
  assert.equal(duration(3900), '1h 05m')
})
