import { python, pythonCli, type PythonRunner } from '../infra/pythonCli.ts'
import { HttpRequestError } from '../infra/httpRequest.ts'
import { setting } from '../infra/env.ts'
import { spawn, type ChildProcess } from 'node:child_process'
import { randomUUID } from 'node:crypto'
import { mkdir, open, readFile, rename, stat, writeFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import type { StorageLocations, StorageOverview, StorageStatus } from '../../shared/types/dataSources.ts'
import { releaseCalendars, type ReleaseCalendars } from '../../shared/lib/releaseSchedule.ts'

// /data-sources: every source, its release calendar and the state of its data
// (orchestration/source_status.py), plus the release-aware scheduler
// (orchestration/scheduler.py) that this server starts. docs/collectors.md.
//   GET  /api/data-sources        reports/source_status.json (rebuilt when no scheduler keeps it fresh)
//   GET  /api/data-sources/freshness  per-source freshness for chart metadata lines (loadSourceFreshness)
//   POST /api/data-sources/sync   {id} or {ids: [...]} or {all: true}: ask the scheduler to sync now
//                                 (JSON only: a cross-site form post cannot send it without a CORS preflight)

export const DATA_SOURCES_PATH = '/api/data-sources'
const REPORT = 'reports/source_status.json'
const CONFIG = 'config/data_sources.json'
// The scheduler rewrites the report every tick (30 s); older means nobody is maintaining it.
const REPORT_MAX_AGE_MS = 90_000
const SOURCE_ID = /^[a-z0-9_]{1,64}$/

export class DataSourcesError extends HttpRequestError {}

type Report = {
  generated_at: string
  scheduler: { running: boolean }
  catalog_sources?: Record<string, string[]>
} & Record<string, unknown>

async function readReport(root: string): Promise<Report | null> {
  try {
    return JSON.parse(await readFile(resolve(root, REPORT), 'utf8')) as Report
  } catch {
    return null
  }
}

// Read the watchdog report and backup receipts without opening database files or traversing either volume.
export async function loadStorageStatus(root: string, now = Date.now()): Promise<StorageStatus> {
  const path = resolve(root, 'state/storage_check.json')
  const [check, info, database_backup, backup_assessment] = await Promise.all([
    readFile(path, 'utf8').then(text => JSON.parse(text) as Partial<StorageStatus>).catch(() => null),
    stat(path).catch(() => null),
    readFile(resolve(root, 'state/storage_database_backup.json'), 'utf8')
      .then(text => JSON.parse(text) as StorageStatus['database_backup']).catch(() => null),
    readFile(resolve(root, 'state/storage_backup_status.json'), 'utf8')
      .then(text => JSON.parse(text) as StorageStatus['backup_assessment']).catch(() => null)
  ])
  return {
    checked_at: check && info ? info.mtime.toISOString() : null,
    stale: Boolean(check && info && now - info.mtimeMs > 10 * 60_000),
    ok: check?.ok ?? null,
    directories: check?.directories ?? {},
    databases: check?.databases ?? {},
    problems: check?.problems ?? [],
    database_backup,
    backup_assessment
  }
}

export async function loadStorageOverview(root: string, run: PythonRunner = runPython, signal?: AbortSignal): Promise<StorageOverview> {
  const [status, locations] = await Promise.all([
    loadStorageStatus(root),
    run(['-m', 'backend.storage', 'locations', '--root', root], root, undefined, signal).then(text => JSON.parse(text) as StorageLocations),
  ])
  return { ...status, locations }
}

const sourceCommand = (step: string) => pythonCli('', {
  maxBuffer: 1024 * 1024,
  timeout: 60_000,
  env: () => ({ ...process.env, SR_STEP: `web:${step}` }),
  error: message => new DataSourcesError(message, 500),
})
const storageLocations = sourceCommand('storage_locations')
const sourceStatus = sourceCommand('source_status')
const runPython: PythonRunner = (args, cwd, input, signal) =>
  (args[1] === 'backend.storage' ? storageLocations : sourceStatus)(args, cwd, input, signal)

// Rebuilding the report reads every source's probes (several databases). Until 2026-12-07 every request that found
// the report older than 90 s spawned its own `python -m backend.orchestration.source_status`: the report goes stale exactly
// when the scheduler's tick is slow (a database busy, the machine swapping), so the page and every chart's
// freshness request piled concurrent rebuilds onto the overloaded system (a feedback loop). Now:
//   * the scheduler is the report's writer; while its heartbeat is alive this server never rebuilds, it serves the
//     last report marked stale (the next tick rewrites it);
//   * without a live scheduler at most ONE rebuild runs per root (single flight), started in the background while
//     the last report is served; a failed or timed-out rebuild backs off (2, 4, 8 ... 30 min), a successful one
//     is not repeated within REBUILD_MIN_INTERVAL_MS.
const SCHEDULER_ALIVE_MS = 180_000            // orchestration/source_status.py HEARTBEAT_STALE_SECONDS
const REBUILD_MIN_INTERVAL_MS = 60_000
const REBUILD_BACKOFF_MS = [120_000, 240_000, 480_000, 960_000, 1_800_000]

type Rebuild = { promise: Promise<void> | null; finishedAt: number; failures: number }
const rebuilds = new Map<string, Rebuild>()

export type StatusFreshness = {
  stale: boolean; age_seconds: number | null; refreshing: boolean; scheduler_alive: boolean
  reason: string | null; last_rebuild_error: string | null
}

async function schedulerHeartbeatAge(root: string, now: number) {
  try {
    const state = JSON.parse(await readFile(resolve(root, 'state/scheduler.json'), 'utf8')) as { heartbeat_at?: string | null }
    const at = state.heartbeat_at ? Date.parse(state.heartbeat_at) : NaN
    return Number.isFinite(at) ? Math.max(0, now - at) : Infinity
  } catch {
    return Infinity
  }
}

function rebuildState(root: string) {
  let state = rebuilds.get(root)
  if (!state) rebuilds.set(root, state = { promise: null, finishedAt: 0, failures: 0 })
  return state
}

function startRebuild(root: string, run: PythonRunner, now: number) {
  const state = rebuildState(root)
  if (state.promise) return state.promise
  const wait = state.failures ? REBUILD_BACKOFF_MS[Math.min(state.failures, REBUILD_BACKOFF_MS.length) - 1] : REBUILD_MIN_INTERVAL_MS
  if (state.finishedAt && now - state.finishedAt < wait) return null
  state.promise = run(['-m', 'backend.orchestration.source_status'], root).then(
    () => { state.failures = 0 },
    () => { state.failures += 1 },
  ).finally(() => {
    state.finishedAt = Date.now()
    state.promise = null
  })
  return state.promise
}

/** The in-flight rebuild of ``root``'s report, if any (tests; the server never waits on it with a report to serve). */
export function pendingSourceStatusRebuild(root: string) {
  return rebuilds.get(root)?.promise ?? null
}

export function resetSourceStatusRebuilds() {
  rebuilds.clear()
}

export async function loadDataSources(root: string, run: PythonRunner = runPython, now = Date.now()) {
  const report = await readReport(root)
  const age = report ? now - Date.parse(report.generated_at) : Infinity
  if (report && age < REPORT_MAX_AGE_MS) return report
  const schedulerAlive = (await schedulerHeartbeatAge(root, now)) < SCHEDULER_ALIVE_MS
  const state = rebuildState(root)
  // With no report at all there is nothing to serve: build one (still single flight), even beside a live scheduler.
  const pending = !schedulerAlive || !report ? startRebuild(root, run, now) : null
  if (!report) {
    if (pending) await pending
    const fresh = await readReport(root)
    if (!fresh) throw new DataSourcesError('Source status report could not be built', 503)
    return fresh
  }
  const status_freshness: StatusFreshness = {
    stale: true,
    age_seconds: Number.isFinite(age) ? Math.round(age / 1000) : null,
    refreshing: Boolean(state.promise),
    scheduler_alive: schedulerAlive,
    reason: schedulerAlive
      ? 'The scheduler is busy (a long tick); it rewrites this report at its next tick'
      : state.promise ? 'No scheduler is running; a rebuild is in progress'
        : state.failures ? 'No scheduler is running; the last rebuild failed and is retried later'
          : 'No scheduler is running; the report is rebuilt at most once a minute',
    last_rebuild_error: state.failures ? 'Source status rebuild failed' : null,
  }
  return { ...report, status_freshness }
}

/**
 * GET /api/data-sources/freshness: the compact per-source block every chart's freshness line reads
 * (orchestration/freshness.py), keyed by source id. Publisher calendar and our collection check are kept apart.
 */
export async function loadSourceFreshness(root: string, run: PythonRunner = runPython, now = Date.now()) {
  const report = await loadDataSources(root, run, now)
  const sources: Record<string, unknown> = {}
  for (const item of (report.sources ?? []) as Array<Record<string, unknown>>) {
    const id = String(item.id)
    const fresh = (item.freshness ?? {}) as Record<string, unknown>
    const schedule = (item.schedule ?? {}) as Record<string, unknown>
    sources[id] = {
      id, name: item.name, publisher: item.publisher ?? null, url: item.url ?? null, release: item.release ?? null,
      health: item.health ?? null,
      data_through: fresh.data_through ?? null,
      data_through_basis: fresh.data_through_basis ?? null,
      data_through_stale: fresh.data_through_stale === true,
      last_updated: fresh.last_updated ?? null,
      last_updated_basis: fresh.last_updated_basis ?? null,
      revision: fresh.revision ?? 0,
      changes: Array.isArray(fresh.changes) ? fresh.changes : [],
      publication: fresh.publication ?? null,
      collection: {
        rule: schedule.rule ?? null, state: schedule.state ?? null,
        last_check: item.manual_entry ? null : schedule.cycle ?? null,
        next_check: item.manual_entry ? null : schedule.next_attempt_at ?? schedule.next_release ?? null,
        last_success: item.manual_entry ? null : item.last_success ?? null
      }
    }
  }
  if (report.catalog_sources) {
    return { generated_at: report.generated_at, sources, catalog: report.catalog_sources }
  }
  // Compatibility with reports written before the scheduler published catalog links.
  const config = JSON.parse(await readFile(resolve(root, CONFIG), 'utf8')) as { sources: Array<{ id: string; catalog?: string[]; providers?: string[] }> }
  const catalog: Record<string, string[]> = {}
  for (const item of config.sources) {
    for (const name of [...(item.catalog ?? []), ...(item.providers ?? [])]) {
      const ids = (catalog[name] ??= [])
      if (!ids.includes(item.id)) ids.push(item.id)
    }
  }
  return { generated_at: report.generated_at, sources, catalog }
}

const calendarCache = new Map<string, { stamp: string; value: ReleaseCalendars }>()

/**
 * The backend's publisher release instants per release schedule (each source's freshness `publication`: the
 * scheduler's holiday-aware rule from config/data_sources.json), for release-status checks computed in this server.
 * Reads the last written report only (never rebuilds it); empty when unavailable, so callers fall back to the plain rule.
 */
export async function loadReleaseCalendars(root: string): Promise<ReleaseCalendars> {
  try {
    const path = resolve(root, REPORT)
    const info = await stat(path)
    const stamp = `${info.mtimeMs}/${info.size}`
    const cached = calendarCache.get(root)
    if (cached?.stamp === stamp) return cached.value
    const report = JSON.parse(await readFile(
      path,
      'utf8'
    )) as { sources?: Array<{
        id: string;
        freshness?: { publication?: Record<string, string | null> | null }
      }> }
    const value = releaseCalendars(Object.fromEntries((report.sources ?? []).map((item) => [item.id, { publication: item.freshness?.publication ?? null }])))
    if (calendarCache.size > 4) calendarCache.clear()
    calendarCache.set(root, { stamp, value })
    return value
  } catch {
    return {}
  }
}

export async function requestSourceSync(root: string, body: Record<string, unknown>, disabled = new Set<string>()) {
  const config = JSON.parse(await readFile(resolve(root, CONFIG), 'utf8')) as { sources: Array<{ id: string; frozen?: boolean | string; manual_entry?: boolean }> }
  let ids: string[]
  if (body.all === true) {
    ids = config.sources.filter((item) => !item.frozen && !item.manual_entry && !disabled.has(item.id)).map((item) => item.id)
  } else {
    const requested = Array.isArray(body.ids) ? body.ids : [body.id]
    if (!requested.length || requested.some((id) => typeof id !== 'string' || !SOURCE_ID.test(id))) {
      throw new DataSourcesError('Body must be {"id": "<source id>"}, {"ids": [...]} or {"all": true}', 400)
    }
    ids = [...new Set(requested as string[])]
    for (const id of ids) {
      const source = config.sources.find((item) => item.id === id)
      if (!source) throw new DataSourcesError(`Unknown data source: ${id}`, 404)
      if (disabled.has(id)) throw new DataSourcesError(`${id} collection is disabled in Data Sources settings`, 409)
      if (source.manual_entry) throw new DataSourcesError(`${id} requires manual entry`, 409)
      if (source.frozen) throw new DataSourcesError(`${id} is frozen (see docs/collectors.md); run it manually`, 409)
    }
  }
  const directory = resolve(root, 'state', 'scheduler_requests')
  await mkdir(directory, { recursive: true })
  for (const id of ids) {
    // Written then renamed with a unique temp name: concurrent requests never clobber each other.
    const target = resolve(directory, `${id}.json`)
    const tmp = `${target}.${process.pid}.${randomUUID()}.tmp`
    await writeFile(tmp, JSON.stringify({ id, requested_at: new Date().toISOString() }))
    await rename(tmp, target)
  }
  const report = await readReport(root)
  return { queued: ids, schedulerRunning: Boolean(report?.scheduler?.running) }
}

const LOCK_BUSY = 75
const RESTART_DELAY_MS = 15_000

/**
 * Keeps `python -m scripts.sync_scheduler` running while this server runs; SR_SCHEDULER=1 enables it.
 * The syncs it starts run in their own sessions, so stopping the server never kills a collector.
 * Returns a stop function.
 */
export function startScheduler(root: string, log: (message: string) => void = console.log) {
  if (process.env.SR_TEST_MODE || setting(root, 'SR_SCHEDULER') !== '1') {
    log('[scheduler] disabled by SR_SCHEDULER')
    return () => {}
  }
  let child: ChildProcess | null = null
  let stopped = false
  let timer: NodeJS.Timeout | null = null
  const restart = (message: string, delay = RESTART_DELAY_MS) => {
    if (stopped || timer) return
    timer = setTimeout(() => {
      timer = null
      void launch()
    }, delay)
    log(message)
  }
  const startupFailed = (error: Error) => restart(`[scheduler] could not start: ${error.message}; retrying`)
  const launch = async () => {
    if (stopped) return
    try {
      await mkdir(resolve(root, 'logs', 'scheduler'), { recursive: true })
      const output = await open(resolve(root, 'logs', 'scheduler', 'scheduler.log'), 'a')
      try {
        if (stopped) return
        const scheduler = spawn(python(root), ['-m', 'scripts.sync_scheduler'], { cwd: root, stdio: ['ignore', output.fd, output.fd] })
        child = scheduler
        scheduler.once('spawn', () => {
          if (!stopped) log(`[scheduler] started (pid ${scheduler.pid}); log: logs/scheduler/scheduler.log`)
        })
        scheduler.once('exit', (code, signal) => {
          if (child !== scheduler) return
          child = null
          // 75: another scheduler holds the lock (a second server, or the previous one still stopping).
          if (code === LOCK_BUSY) {
            restart('[scheduler] another scheduler is running; checking again later', RESTART_DELAY_MS * 4)
          } else {
            restart(`[scheduler] exited with ${signal ?? code}; restarting`)
          }
        })
        scheduler.on('error', (error) => {
          if (child !== scheduler) return
          if (scheduler.pid !== undefined) {
            log(`[scheduler] process error: ${error.message}`)
          } else {
            child = null
            startupFailed(error)
          }
        })
      } finally {
        await output.close().catch((error: Error) => log(`[scheduler] could not close log: ${error.message}`))
      }
    } catch (error) {
      startupFailed(error as Error)
    }
  }
  void launch()
  const stop = () => {
    if (stopped) return
    stopped = true
    if (timer) clearTimeout(timer)
    timer = null
    child?.kill('SIGTERM')
    process.off('exit', stop)  // vite restarts the server on config changes; do not accumulate listeners
  }
  process.once('exit', stop)
  return stop
}
