import assert from 'node:assert/strict'
import { mkdtemp, mkdir, readFile, readdir, rm, utimes, writeFile } from 'node:fs/promises'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import test from 'node:test'
import { collectedDetail, completeness, coverageDetail, groupByCategory, healthCounts, ibkrRows, nextAction, relative, sortSources } from '../src/lib/dataSources.ts'
import type { DataSource } from '../shared/types/dataSources.ts'
import { DataSourcesError, loadDataSources, loadStorageStatus, pendingSourceStatusRebuild, requestSourceSync, resetSourceStatusRebuilds } from '../server/operations/dataSources.ts'

const NOW = Date.parse('2026-10-21T15:00:00Z')

function source(overrides: Partial<DataSource> = {}): DataSource {
  return {
    id: 'eia_weekly', name: 'EIA Weekly', publisher: 'EIA', category: 'Trading-critical', tier: 'fast', url: null,
    description: null, release: 'Wednesday 10:30 ET',
    schedule: { rule: 'Wednesday 10:30', cycle: '2026-10-21T14:30:00+00:00', next_release: '2026-10-28T14:30:00+00:00',
      expected_from: '2026-10-14', received: true, state: 'current', next_attempt_at: '2026-10-28T14:30:00+00:00', overdue_at: null },
    frozen: false, latest_observation: '2026-10-16', latest_basis: 'csv', max_age_days: 7,
    data: { records: 10, first: '2020-01-03', last: '2026-10-16', series: 10, stale_series: 1, incomplete_series: 2,
      complete_share: 0.8, collected_series: 9, collected_share: 0.9, backfill_pending: false,
      numeric_periods: 950, expected_periods: 1000, coverage_share: 0.95, missing_credentials: [], providers: [] },
    jobs: [], last_success: '2026-10-21T14:40:00+00:00', last_failure: null, scheduler: {}, running: false, health: 'current',
    ...overrides
  }
}

test('relative times read naturally in both directions', () => {
  assert.equal(relative('2026-10-21T15:12:00Z', NOW), 'in 12 min')
  assert.equal(relative('2026-10-21T12:00:00Z', NOW), '3 h ago')
  assert.equal(relative('2026-10-24T15:00:00Z', NOW), 'in 3 d')
  assert.equal(relative(null, NOW), '—')
})

test('urgent sources sort first and are counted per state', () => {
  const sources = [source({ id: 'a', name: 'A' }), source({ id: 'b', name: 'B', health: 'failed' }), source({ id: 'c', name: 'C', health: 'awaiting' })]
  assert.deepEqual(sortSources(sources).map((item) => item.id), ['b', 'c', 'a'])
  const counts = healthCounts(sources)
  assert.equal(counts.failed, 1)
  assert.equal(counts.current, 1)
  assert.equal(counts.overdue, 0)
})

test('the next action explains the scheduler decision', () => {
  assert.match(nextAction(source(), NOW), /^Next check .*\(in 7 d\)$/)
  const awaiting = source({ schedule: { ...source().schedule, state: 'awaiting', received: false, next_attempt_at: '2026-10-21T15:10:00Z' } })
  assert.match(nextAction(awaiting, NOW), /^Retry in 10 min/)
  assert.equal(nextAction(source({ running: true }), NOW), 'Sync running')
  const due = source({ schedule: { ...source().schedule, state: 'due', received: false, next_attempt_at: '2026-10-21T14:59:00Z' } })
  assert.equal(nextAction(due, NOW, true), 'Waiting for the running fast sync to finish')
  assert.equal(nextAction(due, NOW, false), 'Sync starts on the next tick')
  assert.equal(nextAction(source({ frozen: true }), NOW), 'Not scheduled (frozen)')
})

test('a source that needs a downloaded file asks for the import', () => {
  const manual = source({ health: 'manual_import', manual_entry: true, schedule: { ...source().schedule, state: 'manual_import', received: false, next_attempt_at: null } })
  assert.equal(nextAction(manual, NOW), 'Import the downloaded file')
  assert.equal(healthCounts([manual]).manual_import, 1)
})

test('planned IBKR closures show reopening without adding a failed source', () => {
  const closed = source({ health: 'planned_offline', schedule: {
    ...source().schedule, state: 'planned_offline', available_from: '2026-10-21T15:15:00Z'
  } })
  assert.match(nextAction(closed, NOW), /^IBKR reopens .*\(in 15 min\)$/)
  const counts = healthCounts([closed])
  assert.equal(counts.planned_offline, 1)
  assert.equal(counts.failed, 0)
})

test('completeness summarises series coverage', () => {
  assert.equal(completeness(source()), '8 of 10 series without source gaps, 1 stale')
  assert.equal(completeness(source({ data: { ...source().data, series: 0 } })), null)
})

test('collected and source coverage are described separately', () => {
  assert.equal(collectedDetail(source()), '9 of 10 series ingested and verified in the latest sync')
  assert.equal(collectedDetail(source({ data: { ...source().data, backfill_pending: true } })),
    '9 of 10 series ingested and verified in the latest sync; historical backfill still running')
  assert.equal(coverageDetail(source()),
    "950 of 1,000 periods have values between each series' first and last observation; 8 of 10 series without source gaps, 1 stale")
  assert.equal(coverageDetail(source({ data: { ...source().data, expected_periods: 0 } })), null)
})

async function repo() {
  const root = await mkdtemp(join(tmpdir(), 'data-sources-'))
  await mkdir(join(root, 'config'))
  await mkdir(join(root, 'reports'))
  await writeFile(join(root, 'config/data_sources.json'), JSON.stringify({ sources: [{ id: 'eia_weekly' }, { id: 'gfw', frozen: true }] }))
  return root
}

test('a fresh report is served as is; a stale one is served marked stale while ONE rebuild runs', async () => {
  resetSourceStatusRebuilds()
  const root = await repo()
  const calls: string[][] = []
  const write = (at: string) => writeFile(
    join(
      root,
      'reports/source_status.json'
    ),
    JSON.stringify({
      generated_at: at,
      scheduler: { running: true },
      sources: []
    })
  )
  await write('2026-10-21T14:59:30Z')
  let release = () => {}
  const gate = new Promise<void>((ok) => {
    release = ok
  })
  const run = async (args: string[]) => {
    calls.push(args)
    await gate
    await write('2026-10-21T15:00:00Z')
    return ''
  }
  assert.equal((await loadDataSources(root, run, NOW)).generated_at, '2026-10-21T14:59:30Z')
  assert.equal(calls.length, 0)
  await write('2026-10-21T14:50:00Z')
  // Ten concurrent requests for a stale report: all get the last report at once, one rebuild starts.
  const served = await Promise.all(Array.from({ length: 10 }, () => loadDataSources(root, run, NOW)))
  assert.deepEqual(calls, [['-m', 'backend.orchestration.source_status']])
  type StatusReport = {
    generated_at?: string
    status_freshness?: { stale?: boolean; refreshing?: boolean; scheduler_alive?: boolean; reason?: string; last_rebuild_error?: string }
  }
  for (const report of served as StatusReport[]) {
    assert.equal(report.generated_at, '2026-10-21T14:50:00Z')
    assert.equal(report.status_freshness?.stale, true)
    assert.equal(report.status_freshness?.refreshing, true)
  }
  release()
  await pendingSourceStatusRebuild(root)
  assert.equal((await loadDataSources(root, run, NOW)).generated_at, '2026-10-21T15:00:00Z')
  assert.equal(calls.length, 1)
})

test('no rebuild while the scheduler is alive; failed rebuilds back off', async () => {
  resetSourceStatusRebuilds()
  const root = await repo()
  await writeFile(join(root, 'reports/source_status.json'), JSON.stringify({ generated_at: '2026-10-21T14:00:00Z', scheduler: { running: true }, sources: [] }))
  await mkdir(join(root, 'state'), { recursive: true })
  await writeFile(join(root, 'state/scheduler.json'), JSON.stringify({ heartbeat_at: '2026-10-21T14:59:00Z' }))
  let calls = 0
  const failing = async () => {
    calls += 1
    throw new DataSourcesError('Source status failed: database busy', 500)
  }
  type FreshnessReport = { status_freshness?: { scheduler_alive?: boolean; reason?: string; last_rebuild_error?: string } }
  const busy = await loadDataSources(root, failing, NOW) as FreshnessReport
  assert.equal(calls, 0)
  assert.equal(busy.status_freshness?.scheduler_alive, true)
  assert.match(busy.status_freshness?.reason ?? '', /scheduler is busy/)
  await writeFile(join(root, 'state/scheduler.json'), JSON.stringify({ heartbeat_at: '2026-10-21T13:00:00Z' }))
  await loadDataSources(root, failing, NOW)
  await pendingSourceStatusRebuild(root)
  assert.equal(calls, 1)
  const after = await loadDataSources(root, failing, Date.now() + 60_000) as FreshnessReport   // inside the 2-minute backoff
  assert.equal(calls, 1)
  assert.equal(after.status_freshness?.last_rebuild_error, 'Source status rebuild failed')
  await loadDataSources(root, failing, Date.now() + 130_000)
  await pendingSourceStatusRebuild(root)
  assert.equal(calls, 2)
})

test('sync requests are validated and written for the scheduler', async () => {
  const root = await repo()
  const result = await requestSourceSync(root, { id: 'eia_weekly' })
  assert.deepEqual(result.queued, ['eia_weekly'])
  const files = await readdir(join(root, 'state/scheduler_requests'))
  assert.deepEqual(files, ['eia_weekly.json'])
  assert.equal(JSON.parse(await readFile(join(root, 'state/scheduler_requests/eia_weekly.json'), 'utf8')).id, 'eia_weekly')
  await assert.rejects(requestSourceSync(root, { id: '../etc' }), (error: DataSourcesError) => error.status === 400)
  await assert.rejects(requestSourceSync(root, { id: 'missing' }), (error: DataSourcesError) => error.status === 404)
  await assert.rejects(requestSourceSync(root, { id: 'gfw' }), (error: DataSourcesError) => error.status === 409)
})

test('categories keep the configured order whatever the sort', () => {
  const order = [source({ id: 'a', category: 'Trading-critical' }), source({ id: 'b', category: 'Fundamentals', health: 'failed' })]
  assert.deepEqual(groupByCategory(sortSources(order), order).map(([category]) => category), ['Trading-critical', 'Fundamentals'])
})

test('sync all queues every source except frozen ones', async () => {
  const root = await repo()
  assert.deepEqual((await requestSourceSync(root, { all: true })).queued, ['eia_weekly'])
  assert.deepEqual((await requestSourceSync(root, { ids: ['eia_weekly', 'eia_weekly'] })).queued, ['eia_weekly'])
  await assert.rejects(requestSourceSync(root, { ids: [] }), (error: DataSourcesError) => error.status === 400)
})

test('IBKR collection rows put failing and stale datasets first, then the fixed dataset order', () => {
  const item = (state: 'current' | 'stale' | 'failing' | 'never_run') => ({ state, cadence: '', rule: '', last_collection_at: null,
    last_observation: null, expected_observation: null, next_expected_at: null, last_failure: null })
  const rows = ibkrRows({
    volatility: item('current'),
    futures: item('current'),
    futures_history: item('stale'),
    settlements: item('failing'),
    other: item('current')
  })
  assert.deepEqual(rows.map(row => row.id), ['settlements', 'futures_history', 'futures', 'volatility', 'other'])
  assert.equal(rows[0].label, 'Settlements')
  assert.equal(rows[4].label, 'other')
})

test('storage status reports measured locations and dated backup evidence independently', async t => {
  const root = await mkdtemp(join(tmpdir(), 'storage-status-'))
  t.after(() => rm(root, { force: true, recursive: true }))
  const state = join(root, 'state')
  await mkdir(state)
  const check = join(state, 'storage_check.json')
  const ssd = '/ssd/db'
  const hdd = '/hdd/db'
  await writeFile(check, JSON.stringify({
    ok: true, directories: { [ssd]: { exists: true, free_gb: 56.6 }, [hdd]: { exists: true, free_gb: 2642 } },
    databases: { system: { path: ssd + '/system.sqlite', exists: true } }
  }))
  await utimes(check, new Date(NOW), new Date(NOW))
  const backup = { path: '/hdd/backups/example', verified_at: new Date(NOW).toISOString() }
  await writeFile(join(state, 'storage_database_backup.json'), JSON.stringify(backup))
  const assessment = {
    assessed_at: new Date(NOW).toISOString(), independent_coverage: 'Partial coverage', retained_copies: []
  }
  await writeFile(join(state, 'storage_backup_status.json'), JSON.stringify(assessment))
  const fresh = await loadStorageStatus(root, NOW)
  assert.equal(fresh.stale, false)
  assert.equal(fresh.directories[ssd].free_gb, 56.6)
  assert.equal(fresh.directories[hdd].free_gb, 2642)
  assert.equal(fresh.databases.system.path, ssd + '/system.sqlite')
  assert.deepEqual(fresh.database_backup, backup)
  assert.deepEqual(fresh.backup_assessment, assessment)
  assert.equal((await loadStorageStatus(root, NOW + 11 * 60_000)).stale, true)
  await writeFile(check, '{"ok":false,"problems":["Storage check timed out"]}')
  const failed = await loadStorageStatus(root)
  assert.equal(failed.ok, false)
  assert.deepEqual(failed.problems, ['Storage check timed out'])
  assert.deepEqual(failed.directories, {})
  assert.deepEqual(failed.database_backup, backup)
})

test('disabled collection cannot be manually queued', async () => {
  const root = await repo()
  const disabled = new Set(['eia_weekly'])
  await assert.rejects(requestSourceSync(root, { id: 'eia_weekly' }, disabled),
    (error: DataSourcesError) => error.status === 409)
  assert.deepEqual((await requestSourceSync(root, { all: true }, disabled)).queued, [])
  assert.deepEqual(await readdir(join(root, 'state/scheduler_requests')), [])
})
