import { python } from '../infra/pythonCli.ts'
import { spawn } from 'node:child_process'
import { createHash, timingSafeEqual } from 'node:crypto'
import type { IncomingMessage } from 'node:http'

// IBKR data collected on the TWS/Gateway host and pushed here (deploy/ibkr-remote.md). Python does the work
// (options/ingest.py); this layer authenticates, restricts to the LAN and streams the body to it.
//   POST /api/ibkr/import   Authorization: Bearer $SR_INGEST_TOKEN, body {schema, origin, rows: [...]}
//                           -> 200 {ok, data: {received, inserted, updated, unchanged, runs_ready, runs_pending_analysis,
//                                              curves_pending_publish, duration_ms}}  (wire schema 1 options, 2 adds futures curves)
//                              400/413 malformed, 401 credentials, 422 {rejected: [{index, key, error}]}, 503 busy/disabled
//   GET  /api/ibkr/status   ingest health (no secrets; LAN only)
// Status is cached briefly. The token comes from the environment or the repository .env, and is never logged or echoed.

export const IBKR_PREFIX = '/api/ibkr'
const MAX_BODY = 32 * 1024 * 1024
const IMPORT_TIMEOUT_MS = 120_000
const STATUS_TIMEOUT_MS = 10_000

export type IngestRunner = (args: string[], cwd: string, input?: string) => Promise<string>
export type Analyzer = (root: string) => void
export type IngestResult = { status: number; body: unknown; headers?: Record<string, string> }

export function isIbkrPath(pathname: string) {
  return pathname === IBKR_PREFIX || pathname.startsWith(`${IBKR_PREFIX}/`)
}

export const runIngest: IngestRunner = (args, cwd, input) => new Promise((ok, fail) => {
  const statusRequest = args[2] === 'status'
  const env = statusRequest ? { ...process.env, SR_STORAGE_LOCK_TIMEOUT: '3' } : process.env
  const child = spawn(python(cwd), args, { cwd, env, stdio: ['pipe', 'pipe', 'ignore'] })
  let stdout = ''
  const timeout = statusRequest ? STATUS_TIMEOUT_MS : IMPORT_TIMEOUT_MS
  const timer = setTimeout(() => child.kill('SIGKILL'), timeout)
  child.stdout.on('data', chunk => {
    stdout += chunk
  })
  child.on('error', error => {
    clearTimeout(timer)
    fail(error)
  })
  child.on('close', code => {
    clearTimeout(timer)
    if (code === 0 && stdout.trim()) ok(stdout)
    else fail(new Error(`IBKR ingest exited with ${code ?? 'a signal'}`))
  })
  child.stdin.on('error', () => {})  // a crashed child closes stdin early; 'close' reports it
  child.stdin.end(input ?? '')
})

/** Fire-and-forget: publish imported futures curves, then analytics (gamma, volatility) for runs that arrived
 *  complete; never blocks the response. */
export const spawnAnalyze: Analyzer = root => {
  try {
    const child = spawn(python(root), ['-m', 'backend.markets.options.ingest', 'analyze'], { cwd: root, detached: true, stdio: 'ignore' })
    child.on('error', error => console.error(`IBKR analytics could not start: ${error.message}`))
    child.unref()
  } catch (error) {
    console.error(`IBKR analytics could not start: ${error instanceof Error ? error.message : error}`)
  }
}

import { isPrivateAddress, readDotEnv, setting } from '../infra/env.ts'
export { isPrivateAddress, readDotEnv, setting }

const digest = (value: string) => createHash('sha256').update(value).digest()

/** Constant-time bearer check (hashing first makes the comparison length-independent). */
export function authorized(header: string | undefined, token: string) {
  const match = /^Bearer\s+(\S+)\s*$/i.exec(header || '')
  return Boolean(token && match && timingSafeEqual(digest(match[1]), digest(token)))
}

async function readBody(req: IncomingMessage): Promise<string | null> {
  const chunks: Buffer[] = []
  let size = 0
  // Closing the request here would drop the connection before the 413 response.
  for await (const chunk of req.iterator({ destroyOnReturn: false }) as AsyncIterable<Buffer>) {
    size += chunk.length
    if (size > MAX_BODY) return null
    chunks.push(chunk)
  }
  return Buffer.concat(chunks).toString('utf8')
}

type Envelope = { ok: true; data: Record<string, unknown> } | { ok: false; status: number; error: string; rejected?: unknown[] }

function parseEnvelope(stdout: string): Envelope {
  try {
    return JSON.parse(stdout) as Envelope
  } catch {
    throw new Error('IBKR ingest returned invalid JSON')
  }
}

/** The legacy collector-to-dashboard path (deploy/ibkr-remote.md) is off unless this host is set to receive it. By default the
 *  dashboard host collects directly from TWS (deploy/ibkr-direct.md), and accepting pushed runs too would ingest a second,
 *  independent collection of the same contracts. */
export function legacyIngestEnabled(root: string) {
  return setting(root, 'IBKR_COLLECTION_MODE').trim().toLowerCase() === 'remote'
}

let statusCache: {
  root: string
  expires: number
  stale?: boolean
  result?: IngestResult
  refresh?: Promise<IngestResult>
} | undefined

async function readStatus(root: string, run: IngestRunner): Promise<IngestResult> {
  const envelope = parseEnvelope(await run(['-m', 'backend.markets.options.ingest', 'status'], root))
  const enabled = Boolean(setting(root, 'SR_INGEST_TOKEN')) && legacyIngestEnabled(root)
  return envelope.ok ? { status: 200, body: { ok: true, ...envelope.data, enabled } }
    : { status: envelope.status, body: envelope }
}

function cachedStatus(root: string) {
  if (statusCache?.root !== root) statusCache = { root, expires: 0 }
  const cache = statusCache
  if (Date.now() >= cache.expires && !cache.refresh) {
    cache.refresh = readStatus(root, runIngest).catch(() => ({
      status: 503, body: { ok: false, error: 'IBKR collection status is temporarily unavailable' }
    })).then(result => {
      if (result.status === 200) cache.result = result
      cache.stale = result.status !== 200
      cache.expires = Date.now() + (result.status === 200 ? 60_000 : 15_000)
      return result
    }).finally(() => { cache.refresh = undefined })
  }
  if (cache.result) {
    return cache.refresh || cache.stale
      ? { ...cache.result, body: { ...cache.result.body as object, stale: true } }
      : cache.result
  }
  return { status: 503, body: { ok: false, error: 'IBKR collection status is temporarily unavailable' } }
}

export async function handleIbkr(root: string, req: IncomingMessage, pathname: string,
  run: IngestRunner = runIngest, analyze: Analyzer = spawnAnalyze): Promise<IngestResult> {
  const method = req.method || 'GET'
  if (!isPrivateAddress(req.socket?.remoteAddress) && setting(root, 'SR_INGEST_ALLOW_PUBLIC') !== '1') {
    return { status: 403, body: { ok: false, error: 'IBKR ingest is only available on the local network' } }
  }
  if (pathname === `${IBKR_PREFIX}/status` && method === 'GET') {
    return run === runIngest ? cachedStatus(root) : readStatus(root, run)
  }
  if (pathname !== `${IBKR_PREFIX}/import`) return { status: 404, body: { ok: false, error: `IBKR route not found: ${method} ${pathname}` } }
  if (method !== 'POST') return { status: 405, body: { ok: false, error: 'Use POST' }, headers: { Allow: 'POST' } }
  if (!legacyIngestEnabled(root)) {
    return { status: 503, body: { ok: false, error: 'IBKR ingest is disabled: this host collects directly from TWS ' +
      "(set IBKR_COLLECTION_MODE=remote to receive a collector host's runs; deploy/ibkr-direct.md)" } }
  }
  const token = setting(root, 'SR_INGEST_TOKEN')
  if (!token) return { status: 503, body: { ok: false, error: 'IBKR ingest is disabled: SR_INGEST_TOKEN is not set on the dashboard host' } }
  if (!authorized(req.headers.authorization, token)) {
    console.warn('IBKR ingest: rejected credentials')
    return { status: 401, body: { ok: false, error: 'missing or invalid bearer token' }, headers: { 'WWW-Authenticate': 'Bearer' } }
  }
  if ((req.headers['content-type'] || '').split(';')[0].trim().toLowerCase() !== 'application/json') {
    return { status: 415, body: { ok: false, error: 'Content-Type must be application/json' } }
  }
  const body = await readBody(req)
  if (body == null) return { status: 413, body: { ok: false, error: `body exceeds ${MAX_BODY} bytes` } }
  const envelope = parseEnvelope(await run(['-m', 'backend.markets.options.ingest', 'import'], root, body))
  if (!envelope.ok) return { status: envelope.status || 500, body: envelope }
  // Also retries runs an interrupted analyze left behind; a concurrent analyze waits for the lock and re-checks.
  // analyze first publishes imported futures curves (wire schema 2) into the pricing store and republishes /pricing.
  if (Number(envelope.data.runs_ready) > 0 || Number(envelope.data.runs_pending_analysis) > 0 ||
      Number(envelope.data.curves_pending_publish) > 0) analyze(root)
  return { status: 200, body: envelope }
}
