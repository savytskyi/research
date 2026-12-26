import test from 'node:test'
import assert from 'node:assert/strict'
import { mkdirSync, mkdtempSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { health } from '../server/operations/health.ts'

const now = new Date('2026-10-29T15:00:00Z')

function repo(scheduler?: Record<string, unknown>, tws?: Record<string, unknown>, built = true) {
  const root = mkdtempSync(join(tmpdir(), 'health-'))
  mkdirSync(join(root, 'state'))
  mkdirSync(join(root, 'frontend', 'dist'), { recursive: true })
  if (built) writeFileSync(join(root, 'frontend', 'dist', 'index.html'), '<html></html>')
  if (scheduler) writeFileSync(join(root, 'state', 'scheduler.json'), JSON.stringify(scheduler))
  if (tws) writeFileSync(join(root, 'state', 'ibkr_tws.json'), JSON.stringify(tws))
  return root
}

test('healthy server, fresh scheduler heartbeat and reachable TWS', () => {
  const root = repo({ pid: 1, heartbeat_at: '2026-10-29T14:59:30+00:00', active: { fast: {} } }, { reachable: true, host: 'tws.example', port: 7496 })
  const report = health(root, 'preview', now)
  assert.equal(report.status, 'ok')
  assert.equal(report.serving, true)
  assert.equal(report.scheduler.heartbeat_age_seconds, 30)
  assert.deepEqual(report.scheduler.running_tiers, ['fast'])
  assert.deepEqual(report.problems, [])
})

test('unavailable provider settings degrade data sync while the scheduler stays live', () => {
  const reason = 'Provider settings are invalid or unreadable.'
  const state = { heartbeat_at: '2026-10-29T14:59:30Z', provider_settings_error: reason }
  const root = repo(state)
  const report = health(root, 'preview', now)
  assert.equal(report.scheduler.stale, false)
  assert.equal(report.scheduler.provider_settings_error, reason)
  assert.equal(report.application.status, 'ok')
  assert.equal(report.data_sync.status, 'degraded')
  assert.equal(report.status, 'degraded')
  assert.ok(report.data_sync.problems.includes(reason))
  writeFileSync(join(root, 'state', 'scheduler.json'), JSON.stringify({ ...state, provider_settings_error: null }))
  const recovered = health(root, 'preview', now)
  assert.equal(recovered.scheduler.provider_settings_error, null)
  assert.equal(recovered.status, 'ok')
})

test('request queue errors degrade data sync until recovery', () => {
  const state = { heartbeat_at: '2026-10-29T14:59:30Z' }
  const root = repo({ ...state, request_queue_errors: { 'pricing.json': 'acknowledgement: Permission denied' } })
  const report = health(root, 'preview', now)
  assert.equal(report.application.status, 'ok')
  assert.equal(report.data_sync.status, 'degraded')
  assert.ok(report.data_sync.problems.includes('Scheduler request queue pricing.json: acknowledgement: Permission denied'))

  const scheduler = join(root, 'state', 'scheduler.json')
  writeFileSync(scheduler, JSON.stringify({ ...state, request_queue_errors: { directory: 'Permission denied' } }))
  assert.ok(health(root, 'preview', now).data_sync.problems.includes('Scheduler request queue directory: Permission denied'))

  writeFileSync(scheduler, JSON.stringify({ ...state, request_queue_errors: {} }))
  assert.equal(health(root, 'preview', now).status, 'ok')
})

test('stale or stopped scheduler and unreachable TWS degrade but keep serving', () => {
  const root = repo(
    { heartbeat_at: '2026-10-29T14:50:00+00:00' },
    {
      reachable: false,
      host: 'tws.example',
      port: 7496,
      unreachable_since: '2026-10-29T14:00:00+00:00'
    }
  )
  const report = health(root, 'preview', now)
  assert.equal(report.status, 'degraded')
  assert.equal(report.serving, true)
  assert.equal(report.scheduler.stale, true)
  assert.equal(report.problems.length, 2)
  assert.doesNotMatch(JSON.stringify(report), /tws\.example|7496/)
  const stopped = health(repo({ heartbeat_at: null, stopped_at: '2026-10-29T14:58:00+00:00' }), 'preview', now)
  assert.match(stopped.problems[0], /stopped at/)
  assert.equal(stopped.scheduler.last_seen_age_seconds, 120)  // a graceful stop counts as a sign of life for the watchdog
  assert.equal(health(repo(), 'preview', now).scheduler.stale, true)
  assert.equal(health(repo(), 'preview', now).scheduler.last_seen_age_seconds, null)
})

test('a fresh manual installation is healthy without a scheduler or source report', () => {
  const report = health(repo(), 'preview', now)
  assert.equal(report.application.status, 'ok')
  assert.equal(report.data_sync.status, 'ok')
  assert.equal(report.serving, true)
})

test('a preview server without a production build cannot serve', () => {
  const report = health(repo({ heartbeat_at: '2026-10-29T14:59:50Z' }, undefined, false), 'preview', now)
  assert.equal(report.serving, false)
  assert.equal(health(repo({ heartbeat_at: '2026-10-29T14:59:50Z' }, undefined, false), 'dev', now).serving, true)
})

test('stale CL futures daily bars degrade health; a holiday-sized gap alone does not', async () => {
  const { expectedSession, missingWeekdays } = await import('../server/operations/health.ts')
  // Thu 5 Nov 2026 13:00 UTC = 08:00 New York: Wednesday's session is the newest completed one.
  assert.equal(expectedSession(new Date('2026-11-05T13:00:00Z')), '2026-11-04')
  // 18:30 New York: Thursday's session completed only 30 min ago (2 h grace), still Wednesday.
  assert.equal(expectedSession(new Date('2026-11-05T23:30:00Z')), '2026-11-04')
  assert.equal(expectedSession(new Date('2026-11-06T01:30:00Z')), '2026-11-05')
  // Weekend: Friday's session; Monday morning still Friday's.
  assert.equal(expectedSession(new Date('2026-11-08T12:00:00Z')), '2026-11-06')
  assert.equal(expectedSession(new Date('2026-11-09T14:00:00Z')), '2026-11-06')
  assert.equal(missingWeekdays('2026-10-28', '2026-11-04'), 5)
  assert.equal(missingWeekdays('2026-11-06', '2026-11-09'), 1)
  const at = new Date('2026-11-05T13:00:00Z')
  const withHistory = (history: Record<string, unknown>) => {
    const root = repo({ heartbeat_at: '2026-11-05T12:59:30+00:00' }, { reachable: true, host: 'tws.example', port: 7496 })
    writeFileSync(join(root, 'state', 'futures_history.json'), JSON.stringify(history))
    return health(root, 'preview', at)
  }
  const current = withHistory({ status: 'ok', last_sessions: { CL: '2026-11-04' }, expected_session: '2026-11-04' })
  assert.equal(current.status, 'ok')
  assert.equal(current.futures_history?.stale, false)
  const stale = withHistory({ status: 'failed', error_kind: 'handshake', last_sessions: { CL: '2026-10-28' }, expected_session: '2026-10-28' })
  assert.equal(stale.status, 'degraded')
  assert.match(
    stale.problems[0],
    /CL futures daily bars stale: latest session 2026-10-28, expected 2026-11-04 \(5 weekday sessions missing\); last run failed \(handshake\)/
  )
  // One weekday missing that the collector (CME calendar) did not expect: a holiday, not stale.
  assert.equal(withHistory({ status: 'ok', last_sessions: { CL: '2026-11-03' }, expected_session: '2026-11-03' }).status, 'ok')
  assert.equal(withHistory({ status: 'ok', last_sessions: { CL: '2026-11-03' }, expected_session: '2026-11-04' }).status, 'degraded')
})

test('deploy integrity: a dirty checkout or incompatible schema degrades health but keeps serving', () => {
  const root = repo({ heartbeat_at: '2026-10-29T14:59:30+00:00' }, { reachable: true, host: 'tws.example', port: 7496 })
  const head = 'a'.repeat(40)
  const write = (state: Record<string, unknown>) =>
    writeFileSync(join(root, 'state', 'deploy_integrity.json'), JSON.stringify({ checked_at: '2026-10-29T14:58:00Z', head, branch: 'main', ...state }))
  assert.equal(health(root, 'preview', now, now, head).integrity, null)  // watchdog has not written it yet
  write({ dirty: false, schema: { code_version: 16, migrations_newest: 16, database_version: 16 }, schema_compatible: true, errors: [], warnings: [] })
  const clean = health(root, 'preview', now, now, head)
  assert.equal(clean.status, 'ok')
  assert.equal(clean.integrity?.stale, false)
  assert.deepEqual(clean.integrity?.warnings, [])
  write({ dirty: true, schema: { code_version: 15, migrations_newest: 16, database_version: 16 }, schema_compatible: false,
          errors: ['uncommitted changes to tracked files in the production checkout: M options/store.py',
                   'options/store.py: SCHEMA_VERSION is 15 but the newest registered migration is 16'],
          warnings: ['nested checkouts/worktrees inside the production checkout: base/'] })
  const dirty = health(root, 'preview', now, now, head)
  assert.equal(dirty.status, 'degraded')
  assert.equal(dirty.serving, true)  // never a 503: the watchdog must not restart the web service over this
  assert.equal(dirty.integrity?.dirty, true)
  assert.equal(dirty.integrity?.schema_compatible, false)
  assert.equal(dirty.problems.length, 2)
  assert.match(dirty.problems[0], /^deploy integrity: uncommitted changes/)
})

test('deploy integrity: a pending web restart and a stale check are warnings only', () => {
  const root = repo({ heartbeat_at: '2026-10-29T14:59:30+00:00' }, { reachable: true, host: 'tws.example', port: 7496 })
  writeFileSync(join(root, 'state', 'deploy_integrity.json'), JSON.stringify({
    checked_at: '2026-10-29T14:00:00Z', head: 'b'.repeat(40), branch: 'main', dirty: false, schema_compatible: true, errors: [], warnings: [] }))
  const report = health(root, 'preview', now, now, 'a'.repeat(40))
  assert.equal(report.status, 'ok')
  assert.equal(report.integrity?.stale, true)
  assert.match(report.integrity?.warnings[0] ?? '', /web server loaded aaaaaaaaa but the checkout is at bbbbbbbbb/)
  assert.match(report.integrity?.warnings[1] ?? '', /stale/)
})

test('application availability and data-sync health are reported separately', () => {
  const root = mkdtempSync(join(tmpdir(), 'health-split-'))
  mkdirSync(join(root, 'state'), { recursive: true })
  mkdirSync(join(root, 'reports'), { recursive: true })
  const now = new Date('2026-12-07T16:40:00Z')
  writeFileSync(join(root, 'state', 'scheduler.json'), JSON.stringify({ pid: 1, heartbeat_at: '2026-12-07T16:39:50Z' }))
  writeFileSync(join(root, 'reports', 'source_status.json'), JSON.stringify({ generated_at: '2026-12-07T16:36:00Z', sources: [
    { id: 'eia_weekly', health: 'current', last_success: '2026-12-07T10:44:24Z', last_failure: null },
    { id: 'nga', health: 'provider_unavailable', last_success: null, last_failure: { at: '2026-12-07T16:22:06Z', reason: 'HTTP 503 maintenance' } },
    { id: 'census', health: 'access_restricted', last_failure: { at: '2026-12-07T16:22:06Z' } },
    { id: 'gateway', health: 'planned_offline', last_failure: { at: '2026-12-07T16:22:06Z' } },
    { id: 'setup', health: 'credentials', last_failure: { at: '2026-12-07T16:22:06Z' } },
    { id: 'publishing', health: 'awaiting', last_failure: { at: '2026-12-07T16:22:06Z' } },
    { id: 'parser', health: 'failed', last_failure: { at: '2026-12-07T16:22:06Z' } },
    { id: 'mysteel', health: 'overdue', last_success: null, last_failure: null },
    { id: 'recovered', health: 'current', last_success: '2026-12-07T12:00:00Z', last_failure: { at: '2026-12-07T11:00:00Z', reason: 'x' } },
    { id: 'gfw', health: 'frozen', frozen: true }
  ] }))
  const report = health(root, 'dev', now, now, null)
  assert.equal(report.application.status, 'ok')
  assert.deepEqual(report.application.problems, [])
  assert.equal(report.data_sync.status, 'degraded')
  assert.deepEqual(report.data_sync.sources?.failing.map(f => f.id), ['parser', 'mysteel'])
  assert.equal(report.data_sync.sources?.counts.frozen, 1)
  assert.doesNotMatch(JSON.stringify(report), /HTTP 503 maintenance/)
  assert.match(report.data_sync.problems[0], /2 sources failing or overdue: parser, mysteel/)
  assert.equal(report.status, 'ok')                 // an upstream outage does not make the dashboard unavailable
})

test('live crypto reports a stale collector and each stopped worker', t => {
  const root = repo({ heartbeat_at: '2026-10-29T14:59:30Z' })
  assert.equal(health(root, 'preview', now).crypto, null)
  const live = process.env.SR_CRYPTO_LIVE
  t.after(() => {
    if (live === undefined) delete process.env.SR_CRYPTO_LIVE
    else process.env.SR_CRYPTO_LIVE = live
  })
  process.env.SR_CRYPTO_LIVE = '1'
  assert.ok(health(root, 'preview', now).data_sync.problems.includes('crypto collector status is stale or missing'))
  const status = join(root, 'state', 'crypto_collector.json')
  const workers = { binance: { pid: 1, silent_seconds: 1 }, hyperliquid: { pid: null } }
  writeFileSync(status, JSON.stringify({ updated_at: now.getTime() - 5000, workers }))
  assert.deepEqual(health(root, 'preview', now).crypto?.problems, ['crypto worker hyperliquid is not running'])
  writeFileSync(status, JSON.stringify({ updated_at: now.getTime() - 5000, workers: { binance: workers.binance } }))
  assert.equal(health(root, 'preview', now).status, 'ok')
  const routed = (median: number) => ({ 'kraken-perp': { pid: 1, silent_seconds: 1, routes: {
    'kraken-perp': { event_to_receipt_ms: [median, 47378, 47646, 47807] }, 'kraken-spot-trades': { gaps: 0 } } } })
  writeFileSync(status, JSON.stringify({ updated_at: now.getTime() - 5000, workers: routed(40632) }))
  const late = health(root, 'preview', now)
  assert.deepEqual(late.crypto?.problems, ['crypto feed kraken-perp is 41 s late: its books are not recorded'])
  assert.equal(late.data_sync.status, 'degraded')
  assert.equal(late.application.status, 'ok')
  writeFileSync(status, JSON.stringify({ updated_at: now.getTime() - 5000, workers: routed(900) }))
  assert.equal(health(root, 'preview', now).status, 'ok')
})
