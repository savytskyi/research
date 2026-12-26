import { fstatSync } from 'node:fs'
import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdtemp, mkdir, writeFile, rm, readFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { cadenceWindows, windowFreshness, windowsAround } from '../server/options/optionsVolatility.ts'
import { runningSnapshot, startOptionsSync, loadOptionsSyncStatus, OptionsSyncError } from '../server/options/optionsSync.ts'
import { attemptMeta, calendarRows, localTime, slotCause, slotMeta, slotRows, todayIn, triggerLabel, windowLabel, type CoverageDay } from '../src/lib/optionsSync.ts'

const plan = { timezone: 'America/New_York', weekdays: [0, 1, 2, 3, 4], windows: [
  { name: 'local_afternoon', start: '15:45', end: '17:15', timezone: 'Europe/Ljubljana' },
  { name: 'post_settlement', start: '14:45', end: '16:45' }] }

test('a window with its own timezone is placed in that zone (15:45 Ljubljana), others in exchange time', () => {
  const now = Date.parse('2026-11-05T10:00:00Z')
  const today = windowsAround(plan, now, 0)
  assert.deepEqual(today.map(w => [w.name, new Date(w.start).toISOString(), new Date(w.end).toISOString()]), [
    ['local_afternoon', '2026-11-05T14:45:00.000Z', '2026-11-05T16:15:00.000Z'],
    ['post_settlement', '2026-11-05T19:45:00.000Z', '2026-11-05T21:45:00.000Z']])
  const summer = windowsAround(plan, Date.parse('2027-06-16T10:00:00Z'), 0)
  assert.equal(new Date(summer[0].start).toISOString(), '2027-06-16T13:45:00.000Z')
  const f = windowFreshness(plan, Date.parse('2026-11-05T14:50:00Z'), Date.parse('2026-11-05T17:00:00Z'))
  assert.equal(f.freshness, 'current')
  assert.equal(f.nextExpected?.name, 'post_settlement')
  assert.match(f.freshnessRule, /15:45-17:15 Europe\/Ljubljana, 14:45-16:45 America\/New_York/)
})

test('attempt labels, triggers and local times', () => {
  assert.deepEqual(attemptMeta('ok'), { label: 'Worked', tone: 'positive' })
  assert.deepEqual(attemptMeta('skipped'), { label: 'TWS unreachable', tone: 'negative' })
  assert.equal(attemptMeta('failed').tone, 'negative')
  assert.equal(triggerLabel('manual'), 'Manual (dashboard)')
  assert.equal(triggerLabel('scheduled'), 'Scheduled')
  assert.equal(localTime('2026-11-05T14:45:00Z', 'Europe/Ljubljana'), 'Thu 05 Nov 15:45')
  assert.equal(localTime('2026-11-05T14:45:00Z', 'Europe/Ljubljana', false), '15:45')
  assert.equal(localTime(null, 'Europe/Ljubljana'), '—')
  assert.equal(todayIn('Europe/Ljubljana', Date.parse('2026-11-05T23:30:00Z')), '2026-11-06')
  assert.equal(windowLabel({ start: '15:45', end: '17:15', timezone: 'Europe/Ljubljana' }, 'Europe/Ljubljana'), '15:45–17:15 local')
  assert.equal(windowLabel({ start: '14:45', end: '16:45', timezone: 'America/New_York' }, 'Europe/Ljubljana'), '14:45–16:45 New York')
})

test('calendar keeps weekdays without a usable snapshot as gaps and stops at the first stored day', () => {
  const run = (id: number, usable: boolean) => ({ id, started_at: '2026-11-04T15:10:00Z', finished_at: null, status: usable ? 'ok' : 'failed', usable,
    observations: usable ? 2514 : 0, complete: 0, contracts_requested: 2600, error: null })
  const coverage: CoverageDay[] = [
    { date: '2026-11-04', runs: [run(24, true)], usable: 1, observations: 2514 },
    { date: '2026-11-02', runs: [run(23, false)], usable: 0, observations: 0 },
    { date: '2026-10-30', runs: [run(22, true)], usable: 1, observations: 2726 }]
  const rows = calendarRows(coverage, '2026-11-05', 30)
  assert.deepEqual(rows.map(r => [r.date, r.weekday, r.gap]), [
    ['2026-11-05', 'Thu', true], ['2026-11-04', 'Wed', false], ['2026-11-03', 'Tue', true], ['2026-11-02', 'Mon', true], ['2026-10-30', 'Fri', false]])
  assert.equal(calendarRows(coverage, '2026-11-05', 2).length, 2)
})

test('manual sync spawns a detached snapshot with the manual trigger, refuses while one runs', async () => {
  const root = await mkdtemp(join(tmpdir(), 'options-sync-'))
  try {
    const calls: Array<{ cmd: string; args: string[]; options: Record<string, unknown> }> = []
    const fake = ((cmd: string, args: string[], options: Record<string, unknown>) => {
      calls.push({ cmd, args, options })
      const [, stdout, stderr] = options.stdio as [string, number, number]
      assert.equal(stdout, stderr)
      assert(fstatSync(stdout).isFile())
      return { pid: 4242, once() {}, unref() {} }
    }) as unknown as Parameters<typeof startOptionsSync>[1]
    const out = startOptionsSync(root, fake, new Date('2026-11-05T14:45:00Z'))
    assert.equal(out.started, true)
    const [, logFd] = calls[0].options.stdio as [string, number]
    assert.throws(() => fstatSync(logFd), { code: 'EBADF' })
    assert.equal(out.log, 'logs/options_sync/20261105T144500Z_manual.log')
    assert.deepEqual(calls[0].args, ['-m', 'scripts.sync_options_manual'])
    assert.equal(calls[0].options.detached, true)
    assert.equal((calls[0].options.env as Record<string, string>).OPTIONS_SYNC_TRIGGER, 'manual')
    await mkdir(join(root, 'state'), { recursive: true })
    await writeFile(
      join(
        root,
        'state/options_sync_running.json'
      ),
      JSON.stringify({
        pid: process.pid,
        trigger: 'scheduled',
        started_at: '2026-11-05T14:45:00Z'
      })
    )
    assert.equal(runningSnapshot(root)?.trigger, 'scheduled')
    assert.throws(() => startOptionsSync(root, fake), (e: unknown) => e instanceof OptionsSyncError && e.status === 409)
    await writeFile(join(root, 'state/options_sync_running.json'), JSON.stringify({ pid: 2 ** 22 + 12345, trigger: 'manual', started_at: 'x' }))
    assert.equal(runningSnapshot(root), null)  // a marker left by a dead process does not block
    assert.ok((await readFile(join(root, 'logs/options_sync/20261105T144500Z_manual.log'), 'utf8')) === '')
  } finally { await rm(root, { recursive: true, force: true }) }
})

test('status relays the Python envelope and its errors', async () => {
  assert.deepEqual(
    await loadOptionsSyncStatus(
      '/x',
      async args => {
        assert.deepEqual(
          args,
          [
            '-m',
            'backend.markets.options.sync_history',
            'status'
          ]
        )
        return '{"ok":true,"data":{"a":1}}'
      }
    ),
    { a: 1 }
  )
  await assert.rejects(loadOptionsSyncStatus('/x', async () => '{"ok":false,"status":500,"error":"boom"}'), /boom/)
})

test('snapshot cadence slots match options/pipeline.py cadence_windows', () => {
  const base = { session_start: '08:00', session_end: '13:30', latest_start: '14:10', window_minutes: 45 }
  assert.deepEqual(cadenceWindows({ ...base, interval_hours: 3 }), [
    { name: 'morning', start: '08:00', end: '08:45' }, { name: 'intraday_1045', start: '10:45', end: '11:30' },
    { name: 'post_settlement', start: '13:30', end: '14:10' }])
  assert.deepEqual(cadenceWindows({ ...base, interval_hours: 2 }).map(w => w.start), ['08:00', '09:50', '11:40', '13:30'])
  assert.deepEqual(cadenceWindows({ ...base, interval_hours: 4 }).map(w => w.start), ['08:00', '13:30'])
  assert.deepEqual(cadenceWindows({ ...base, interval_hours: 6 }).map(w => w.start), ['08:00', '13:30'])
})

test('scheduled slots: badges, cause of failures, and no early miss', () => {
  const slot = (name: string, start: string, end: string, extra = {}) => ({ date: '2026-11-12', name, start, end, ...extra })
  const now = Date.parse('2026-11-12T15:50:00Z')  // Thursday 10:50 New York
  const rows = slotRows([
    slot('post_settlement', '2026-11-12T18:30:00Z', '2026-11-12T19:10:00Z', { status: 'upcoming' }),
    slot('intraday_1045', '2026-11-12T15:45:00Z', '2026-11-12T16:30:00Z', { status: 'open' }),
    slot('morning', '2026-11-12T13:00:00Z', '2026-11-12T13:45:00Z', { status: 'completed', run_id: 42 }),
  ], now)
  assert.deepEqual(rows.map(r => [r.name, r.state]), [['post_settlement', 'upcoming'], ['intraday_1045', 'open'], ['morning', 'completed']])
  assert.deepEqual(['upcoming', 'open', 'running', 'completed', 'failed', 'missed'].map(s => slotMeta(s as never).label),
    ['Upcoming', 'Window open', 'Running', 'Completed', 'Failed', 'Missed'])
  const attempts = [{ run_id: null, started_at: null, status: 'skipped', error: null, kind: 'tws' as const },
    { run_id: null, started_at: null, status: 'failed', error: 'lines', kind: 'lines_busy' as const }]
  assert.equal(slotCause(slot('x', '', '', { attempts })), 'TWS not reachable, IBKR market-data lines busy')
})
