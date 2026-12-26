import assert from 'node:assert/strict'
import { test } from 'node:test'
import { mkdir, mkdtemp, rm, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { monthTicks, pct, pp, startNote, tickLabel, unadjustedNote, yTicks } from '../src/lib/wtiXop.ts'
import { loadWtiXop } from '../server/markets/wtiXop.ts'
import type { WtiXopPeriod } from '../src/types/wtiXop.ts'

const period = (over: Partial<WtiXopPeriod> = {}): WtiXopPeriod => ({
  key: '1W',
  anchor: '2026-10-30',
  end: '2026-11-06',
  relative_pp: -3.0,
  reading: 'Both fell; XOP underperformed WTI by 3.0 pp.',
  wti: {
    start: '2026-10-30',
    end: '2026-11-06',
    return_pct: -12.0,
    contract_start: 'CLZ26',
    contract_end: 'CLZ26',
    rolls: [],
    cl1_start: 100.0,
    cl1_end: 88.0,
    unadjusted_return_pct: -12.0
  },
  xop: { start: '2026-10-30', end: '2026-11-06', return_pct: -15.0 },
  points: [{ date: '2026-10-30', wti: 0, xop: 0 }, { date: '2026-11-06', wti: -12.0, xop: -15.0 }],
  ...over
})

test('percent and percentage-point labels use a true minus and no sign at zero', () => {
  assert.equal(pct(-12.0), '−12.0%')
  assert.equal(pct(5.075), '+5.1%')
  assert.equal(pct(0), '0.0%')
  assert.equal(pct(null), '—')
  assert.equal(pp(-3.0), '−3.0 pp')
  assert.equal(pp(0.04), '0.0 pp')
  assert.equal(pp(-0.04), '0.0 pp')
  assert.equal(pp(2.449), '+2.4 pp')
})

test('the unadjusted CL1 change is shown only when the window contains a roll', () => {
  assert.equal(unadjustedNote(period()), null)
  const rolled = period({ wti: {
      ...period().wti,
      rolls: [{
        date: '2026-10-15',
        from: 'CLX26',
        to: 'CLZ26'
      }],
      contract_start: 'CLX26',
      unadjusted_return_pct: -5.4437,
      return_pct: -4.4592
    } })
  assert.match(unadjustedNote(rolled)!, /^CL1 level change −5\.4% \(CLX26 → CLZ26, 1 roll\)/)
})

test('different start sessions are explained; equal ones are not', () => {
  assert.equal(startNote(period()), null)
  const juneteenth = period({ anchor: '2026-06-19', wti: { ...period().wti, start: '2026-06-19' }, xop: { ...period().xop, start: '2026-06-18' } })
  assert.match(startNote(juneteenth)!, /WTI 2026-06-19, XOP 2026-06-18/)
})

test('y ticks are evenly spaced round steps covering zero and every plotted value', () => {
  assert.deepEqual(yTicks(period()), [-15, -12.5, -10, -7.5, -5, -2.5, 0])
  const up = yTicks(period({ points: [{ date: 'a', wti: 0, xop: 0 }, { date: 'b', wti: 76.9, xop: 36.3 }, { date: 'c', wti: -3, xop: null }] }))
  assert.deepEqual(up, [-20, 0, 20, 40, 60, 80])
  const flat = yTicks(period({ points: [{ date: 'a', wti: 0, xop: 0 }, { date: 'b', wti: 0.1, xop: -0.2 }] }))
  assert.ok(flat.length >= 2 && flat[0] <= -0.2 && flat.at(-1)! >= 0.1)
  for (const ticks of [up, flat]) assert.ok(ticks.slice(1).every((t, i) => Math.abs(t - ticks[i] - (ticks[1] - ticks[0])) < 1e-9))
})

test('month ticks fall on the first session of each new month, labelled once', () => {
  const p = period({ key: '1Y', points: ['2025-11-10', '2025-11-28', '2025-12-01', '2025-12-31', '2026-01-02'].map(date => ({ date, wti: 0, xop: 0 })) })
  assert.deepEqual(monthTicks(p), ['2025-12-01', '2026-01-02'])
  assert.equal(tickLabel('2025-12-01', true), 'Dec 25')
  assert.equal(tickLabel('2026-11-04', false), '11-04')
})

test('the route caches on its input files and surfaces a Python error envelope', async () => {
  const root = await mkdtemp(join(tmpdir(), 'wtixop-'))
  let calls = 0
  const ok = await loadWtiXop(root, async () => {
    calls++
    return JSON.stringify({ ok: true, data: { available: false } })
  })
  assert.deepEqual(ok, { available: false })
  await loadWtiXop(root, async () => {
    calls++
    return '{}'
  })
  assert.equal(calls, 1)  // inputs unchanged: cached
  await mkdir(join(root, 'state'))
  await writeFile(join(root, 'state/equity_history.json'), '{}')
  await assert.rejects(loadWtiXop(root, async () => JSON.stringify({ ok: false, status: 500, error: 'ValueError: boom' })), /boom/)
  await rm(root, { recursive: true })
})

test('identical file stamps in different research roots cannot share a response', async () => {
  const run = async (_args: string[], root: string) => JSON.stringify({ ok: true, data: { root } })
  for (const root of ['/tmp/wti-xop-missing-a', '/tmp/wti-xop-missing-b']) {
    assert.deepEqual(await loadWtiXop(root, run), { root })
  }
})
