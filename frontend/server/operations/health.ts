import { readFileSync, statSync } from 'node:fs'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { BUILD_REVISION_FILE, checkoutHead, commitId } from '../infra/buildRevision.ts'
import { setting } from '../infra/env.ts'

// Liveness and readiness of the dashboard host (deploy/README.md).
//   GET /api/health  -> 200 {status: ok|degraded, server, build, scheduler, tws, futures_history, integrity, problems,
//                             application: {status, problems}, data_sync: {status, problems, sources...}}
//   application = can the dashboard serve and keep collecting (build, scheduler heartbeat, deploy integrity);
//   data_sync   = are the collected data current (TWS, CL bars, per-source failures/overdue from
//                 reports/source_status.json). `status`/`problems` stay the union of both, as before.
//                       503 only when the server cannot serve the dashboard (no production build)
// The launchd watchdog (deploy/healthcheck.sh) restarts the web service on a failed request and the scheduler
// service on a stale heartbeat. A degraded collector (TWS asleep, one failed job) is reported, never restarted:
// that is what /api/ibkr/status and the Data Sources page are for.

export const HEALTH_PATH = '/api/health'
// The scheduler ticks every 30 s and saves its state each tick; a long tick (source status rebuild) takes ~1 min.
export const SCHEDULER_STALE_SECONDS = 300
// The watchdog (every 2 min) writes the deploy integrity file (deploy/preflight.py --status-json).
export const INTEGRITY_STALE_SECONDS = 900

type Json = Record<string, unknown>

function readJson(path: string): Json | null {
  try {
    return JSON.parse(readFileSync(path, 'utf8')) as Json
  } catch {
    return null
  }
}

// CL daily bars (pricing/futures_history.py) are requested once a CME session completes at 18:00 New York; two hours later
// the newest completed weekday session is expected. Two missing weekdays are stale whatever the calendar (one may be a
// CME holiday); one is stale when the collector itself, which knows the CME calendar, expected it.
export const HISTORY_GRACE_MS = 2 * 3_600_000
const DAY_MS = 86_400_000

function newYorkDate(at: Date) {
  const parts = Object.fromEntries(new Intl.DateTimeFormat('en-US', { timeZone: 'America/New_York', year: 'numeric',
    month: '2-digit', day: '2-digit', hour: '2-digit', hourCycle: 'h23' }).formatToParts(at).map(p => [p.type, p.value]))
  return { day: Date.UTC(+parts.year, +parts.month - 1, +parts.day), hour: +parts.hour }
}

const weekday = (day: number) => new Date(day).getUTCDay() % 6 !== 0
const isoDay = (day: number) => new Date(day).toISOString().slice(0, 10)

/** Newest completed weekday session at `now` minus the grace (holidays not known here). */
export function expectedSession(now: Date) {
  const { day, hour } = newYorkDate(new Date(now.getTime() - HISTORY_GRACE_MS))
  let trading = hour >= 18 ? day + DAY_MS : day
  while (!weekday(trading)) trading += DAY_MS
  let previous = trading - DAY_MS
  while (!weekday(previous)) previous -= DAY_MS
  return isoDay(previous)
}

/** Weekdays after `last` up to and including `expected`. */
export function missingWeekdays(last: string, expected: string) {
  let count = 0
  for (let day = Date.parse(`${last}T00:00:00Z`) + DAY_MS; day <= Date.parse(`${expected}T00:00:00Z`); day += DAY_MS) {
    if (weekday(day)) count++
  }
  return count
}

function futuresHistory(state: Json | null, now: Date) {
  if (!state) return null
  const last = (state.last_sessions as Json | undefined)?.CL
  const lastSession = typeof last === 'string' ? last : null
  const expected = expectedSession(now)
  const missing = lastSession ? missingWeekdays(lastSession, expected) : null
  const collectorExpected = typeof state.expected_session === 'string' ? state.expected_session : null
  const stale = lastSession == null || (missing ?? 0) >= 2 ||
    ((missing ?? 0) >= 1 && collectorExpected != null && lastSession < collectorExpected)
  return { last_session: lastSession, expected_session: expected, missing_sessions: missing, stale,
           last_run_status: state.status ?? null, last_ok_at: state.last_ok_at ?? null, error_kind: state.error_kind ?? null }
}

// Deploy integrity (deploy/README.md): deployed commit, uncommitted code in the production checkout, options schema
// compatibility. Errors degrade health (never restart anything: the watchdog acts only on failed requests and a stale
// scheduler); warnings are informational.
function integrity(state: Json | null, now: Date, loadedHead: string | null, standalone: boolean) {
  if (!state) return null
  const checkedAge = age(state.checked_at, now)
  const head = typeof state.head === 'string' ? state.head : null
  const warnings = Array.isArray(state.warnings) ? state.warnings.map(String) : []
  if (!standalone && loadedHead && head && loadedHead !== head) {
    warnings.push(`web server loaded ${loadedHead.slice(0, 9)} but the checkout is at ${head.slice(0, 9)}: restart com.savytskyi-research.web to serve it`)
  }
  const stale = checkedAge == null || checkedAge > INTEGRITY_STALE_SECONDS
  if (stale) warnings.push(`deploy integrity check is stale (last ${state.checked_at ?? 'never'})`)
  return {
    checked_at: state.checked_at ?? null,
    stale,
    head,
    branch: state.branch ?? null,
    server_head: loadedHead,
    dirty: state.dirty === true,
    schema: state.schema ?? null,
    schema_compatible: state.schema_compatible !== false,
    errors: Array.isArray(state.errors) ? state.errors.map(String) : [],
    warnings
  }
}

// The collector rewrites its status every 10 s. Each worker publishes every 2 s.
export const CRYPTO_STALE_SECONDS = 60
// The collector discards books that arrive later than this (MAX_EVENT_DELAY_MS in flow_decode.py).
export const CRYPTO_LATE_MS = 10_000

/** Feeds whose typical event arrived too late to be recorded. The worker itself looks healthy meanwhile. */
function lateFeeds(worker: Json) {
  return Object.entries((worker.routes ?? {}) as Record<string, Json>).flatMap(([route, summary]) => {
    const median = Number((summary.event_to_receipt_ms as number[] | undefined)?.[0])
    return median > CRYPTO_LATE_MS ? [`crypto feed ${route} is ${Math.round(median / 1000)} s late: its books are not recorded`] : []
  })
}

function cryptoCollector(root: string, now: Date) {
  if (setting(root, 'SR_CRYPTO_LIVE') !== '1') return null
  const state = readJson(resolve(root, 'state', 'crypto_collector.json'))
  const updated = typeof state?.updated_at === 'number' ? state.updated_at : null
  const statusAge = updated == null ? null : Math.round((now.getTime() - updated) / 1000)
  const stale = statusAge == null || statusAge > CRYPTO_STALE_SECONDS
  const workers = (state?.workers ?? {}) as Record<string, Json>
  const problems = stale ? ['crypto collector status is stale or missing']
    : Object.entries(workers).flatMap(([name, worker]) => worker.pid == null ? [`crypto worker ${name} is not running`]
      : Number(worker.silent_seconds) > CRYPTO_STALE_SECONDS / 2 ? [`crypto worker ${name} is not responding`] : lateFeeds(worker))
  return { status: problems.length ? 'degraded' : 'ok', status_age_seconds: statusAge, problems, workers }
}

// The scheduler rebuilds reports/source_status.json every few minutes; older than this the section itself is stale.
export const SOURCE_STATUS_STALE_SECONDS = 1800
const SOURCE_PROBLEM_HEALTH = new Set(['overdue', 'failed', 'stale'])

export function dataSync(report: Json | null, now: Date) {
  const sources = Array.isArray(report?.sources) ? (report!.sources as Json[]) : []
  const counts: Record<string, number> = {}
  const failing: { id: string, health: string, reason: string | null, at: string | null }[] = []
  for (const source of sources) {
    const state = String(source.health ?? 'unknown')
    counts[state] = (counts[state] ?? 0) + 1
    if (source.frozen) continue                       // disabled by decision: reported in counts, not a failure
    const failure = (source.last_failure ?? null) as Json | null
    if (SOURCE_PROBLEM_HEALTH.has(state)) {
      // Keep upstream exception text in private source diagnostics.
      failing.push({ id: String(source.id), health: state, reason: null,
                     at: failure?.at ? String(failure.at) : null })
    }
  }
  const generatedAge = age(report?.generated_at, now)
  return {
    generated_at: report?.generated_at ?? null,
    age_seconds: generatedAge,
    stale: generatedAge == null || generatedAge > SOURCE_STATUS_STALE_SECONDS,
    total: sources.length,
    counts,
    failing
  }
}

function age(iso: unknown, now: Date) {
  const time = typeof iso === 'string' ? Date.parse(iso) : NaN
  return Number.isFinite(time) ? Math.round((now.getTime() - time) / 1000) : null
}

// The source report lives on the external volume. Refresh it without blocking the dashboard
// or the watchdog's response when a collector is holding up I/O on that volume.
let statusSnapshot: { root: string; report: Json | null; nextRead: number; pending?: Promise<void> } | undefined

export function cachedSourceStatus(root: string) {
  if (statusSnapshot?.root !== root) statusSnapshot = { root, report: null, nextRead: 0 }
  const snapshot = statusSnapshot
  if (!snapshot.pending && Date.now() >= snapshot.nextRead) {
    snapshot.pending = readFile(resolve(root, 'reports', 'source_status.json'), 'utf8')
      .then(data => { snapshot.report = JSON.parse(data) as Json })
      .catch(() => { /* Keep the last complete report, whose age is shown by health. */ })
      .finally(() => {
        snapshot.nextRead = Date.now() + 15_000
        snapshot.pending = undefined
      })
  }
  return snapshot.report
}

export function health(root: string, mode: 'dev' | 'preview', now = new Date(), startedAt = new Date(now.getTime() - process.uptime() * 1000),
                       loadedHead: string | null = null,
                       sourceReport = readJson(resolve(root, 'reports', 'source_status.json')), standalone = false,
                       checkout = checkoutHead(root)) {
  const problems: string[] = []
  const syncProblems: string[] = []
  const builtServer = standalone
    ? commitId(readJson(resolve(root, 'frontend', 'dist-server', BUILD_REVISION_FILE))?.revision)
    : null
  if (standalone && checkout && builtServer !== checkout) {
    problems.push(`server bundle revision ${builtServer ?? 'unknown'} differs from checkout ${checkout}. Rebuild the server bundle.`)
  }
  if (standalone && builtServer && loadedHead !== builtServer) {
    problems.push(`running server revision ${loadedHead ?? 'unknown'} differs from built server ${builtServer}. Restart the web service after verifying the build.`)
  }
  let build: { built_at: string; revision: string | null } | null = null
  if (mode === 'preview') {
    try {
      const built = statSync(resolve(root, 'frontend', 'dist', 'index.html')).mtime
      const frontend = commitId(readJson(resolve(root, 'frontend', 'dist', BUILD_REVISION_FILE))?.revision)
      build = { built_at: built.toISOString(), revision: frontend }
      const expected = checkout ?? builtServer ?? (standalone ? loadedHead : null)
      if (expected && frontend !== expected) {
        problems.push(`frontend assets revision ${frontend ?? 'unknown'} differs from expected revision ${expected}. Rebuild the frontend assets.`)
      }
    } catch {
      problems.push('no production build (frontend/dist/index.html)')
    }
  }
  const state = readJson(resolve(root, 'state', 'scheduler.json'))
  const deploy = integrity(readJson(resolve(root, 'state', 'deploy_integrity.json')), now, loadedHead, standalone)
  const schedulerExpected = state != null || deploy != null || setting(root, 'SR_SCHEDULER') === '1'
  const heartbeatAge = age(state?.heartbeat_at, now)
  const queueErrors = state?.request_queue_errors
  const queueProblems = queueErrors && typeof queueErrors === 'object' && !Array.isArray(queueErrors)
    ? Object.entries(queueErrors).flatMap(([entry, error]) => typeof error === 'string'
      ? [`Scheduler request queue ${entry}: ${error}`] : [])
    : []
  const scheduler = {
    pid: state?.pid ?? null,
    provider_settings_error: typeof state?.provider_settings_error === 'string' ? state.provider_settings_error : null,
    heartbeat_at: state?.heartbeat_at ?? null,
    heartbeat_age_seconds: heartbeatAge,
    stopped_at: state?.stopped_at ?? null,
    // Last sign of life (heartbeat, else a graceful stop): the watchdog restarts only when this is old, so a scheduler
    // that just stopped for a restart or handover is given time to come back.
    last_seen_age_seconds: heartbeatAge ?? age(state?.stopped_at, now),
    running_tiers: Object.keys((state?.active as Json | undefined) ?? {}),
    stale: heartbeatAge == null || heartbeatAge > SCHEDULER_STALE_SECONDS
  }
  if (schedulerExpected && scheduler.stale) problems.push(state?.stopped_at ? `scheduler stopped at ${state.stopped_at}` : 'scheduler heartbeat is stale or missing')
  const tws = readJson(resolve(root, 'state', 'ibkr_tws.json'))
  const startsAt = Date.parse(String(tws?.available_from ?? ''))
  const endsAt = Date.parse(String(tws?.available_until ?? ''))
  const expectedOffline = Number.isFinite(startsAt) && Number.isFinite(endsAt) &&
    (now.getTime() < startsAt || now.getTime() >= endsAt)
  if (tws && tws.reachable === false && !expectedOffline) syncProblems.push(`TWS unreachable since ${tws.unreachable_since ?? 'unknown'}`)
  const history = futuresHistory(readJson(resolve(root, 'state', 'futures_history.json')), now)
  if (history?.stale) {
    syncProblems.push(`CL futures daily bars stale: latest session ${history.last_session ?? 'none'}, expected ${history.expected_session}` +
      (history.missing_sessions ? ` (${history.missing_sessions} weekday session${history.missing_sessions > 1 ? 's' : ''} missing)` : '') +
      (history.error_kind ? `; last run ${history.last_run_status} (${history.error_kind})` : ''))
  }
  for (const error of deploy?.errors ?? []) problems.push(`deploy integrity: ${error}`)
  const appProblems = [...problems]
  if (scheduler.provider_settings_error) syncProblems.push(scheduler.provider_settings_error)
  if (typeof state?.storage_unavailable === 'string') syncProblems.push('data storage is not mounted; collection paused')
  syncProblems.push(...queueProblems)
  const sources = dataSync(sourceReport, now)
  const crypto = cryptoCollector(root, now)
  syncProblems.push(...crypto?.problems ?? [])
  const audit = readJson(resolve(root, 'state', 'data_integrity.json'))
  // Source failures are listed in data_sync only (an upstream outage is not a dashboard fault); TWS and CL bars stay in
  // the top-level problems as before.
  problems.push(...syncProblems)
  const sourceProblems = [...syncProblems]
  if (sources.stale && (sourceReport != null || schedulerExpected)) sourceProblems.push(`source status is stale (generated ${sources.generated_at ?? 'never'})`)
  if (audit?.incomplete || Number(audit?.flagged ?? 0) > 0) sourceProblems.push('Database integrity audit needs review')
  if (sources.failing.length) sourceProblems.push(`${sources.failing.length} source${sources.failing.length > 1 ? 's' : ''} failing or overdue: ` +
    sources.failing.map(f => f.id).join(', '))
  return {
    status: problems.length ? 'degraded' : 'ok',
    application: { status: appProblems.length ? 'degraded' : 'ok', problems: appProblems },
    data_sync: { status: sourceProblems.length ? 'degraded' : 'ok', problems: sourceProblems, sources },
    checked_at: now.toISOString(),
    server: { mode, revision: loadedHead, built_revision: builtServer, pid: process.pid, started_at: startedAt.toISOString(), node: process.version },
    build,
    checkout_revision: checkout,
    scheduler,
    tws: tws && { reachable: expectedOffline ? null : tws.reachable, checked_at: tws.checked_at,
      unreachable_since: expectedOffline ? null : tws.unreachable_since, expected_offline: expectedOffline,
      available_from: tws.available_from, available_until: tws.available_until },
    futures_history: history,
    crypto,
    integrity: deploy,
    data_integrity: audit && { checked_at: audit.checked_at, incomplete: audit.incomplete, flagged: audit.flagged },
    problems,
    // The only condition this process can fix by restarting itself.
    serving: mode === 'dev' || build != null
  }
}
