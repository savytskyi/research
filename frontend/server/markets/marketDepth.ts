import { startPython } from '../infra/pythonCli.ts'
import { HttpRequestError } from '../infra/httpRequest.ts'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'

// Market Depth (docs/market-depth.md): Python does the work (python -m backend.markets.market_depth, which reads
// market_depth.duckdb and the verified recordings); this layer validates parameters and bounds the request.
//   GET /api/market-depth/status                         the Data Sources summary (state/market_depth_archive.json)
//   GET /api/market-depth/instruments[?alias=&symbol=]   instruments with time ranges and recordings
//   GET /api/market-depth/bars?alias=&start=&end=[&interval=60]   OHLCV from canonical trades (ticks and price)
//   GET /api/market-depth/trades?alias=&start=&end=[&limit=]       canonical trade prints, oldest first
//   GET /api/market-depth/book?alias=&at=[&levels=20]    replayed order book just after `at`
// start/end/at: ISO-8601 instants or integer epoch nanoseconds. 503 when SR_DEPTH_ARCHIVE_ROOT is not set.

export const MARKET_DEPTH_PREFIX = '/api/market-depth'
const SUMMARY = 'state/market_depth_archive.json'
const ALIAS = /^[\w .:@#/+-]{1,128}$/
const MAX_TRADE_ROWS = 50_000
const MAX_TRADE_WINDOW_NS = 24n * 3600n * 1_000_000_000n
const MAX_BAR_WINDOW_NS = 169n * 3600n * 1_000_000_000n // Seven trading dates can include a DST change.
const MAX_BAR_BUCKETS = 10_000n
const TIMEOUT_MS = 120_000
const INT64_MAX = 2n ** 63n - 1n

export class MarketDepthError extends HttpRequestError {}

export type MarketDepthRunner = (args: string[], cwd: string, signal?: AbortSignal) => Promise<string>

export const runMarketDepth: MarketDepthRunner = async (args, cwd, signal) => {
  signal?.throwIfAborted()
  const historical = args[0] === 'history'
  const viewport = args[0] === 'crypto-viewport' || ['crypto-calendar', 'crypto-selection'].includes(args[0]) || historical && args[1] === 'heatmap'
  const timeout = historical && viewport ? 45_000 : TIMEOUT_MS
  const maxBuffer = (historical || viewport ? 16 : 256) * 1024 * 1024
  const { child, result } = startPython(cwd, ['-m', 'backend.markets.market_depth', '--json-safe', ...args],
    { timeout, maxBuffer, lowPriority: viewport })
  // Wait for execFile to reap the worker before another replay uses its slot.
  const stop = () => child.kill('SIGTERM')
  signal?.addEventListener('abort', stop, { once: true })
  const { failure, stdout, stderr } = await result
  signal?.removeEventListener('abort', stop)
  signal?.throwIfAborted()
  if (!failure) return stdout
  if (viewport && failure.killed) throw new MarketDepthError('Market Depth query timed out. Choose a shorter window.', 504)
  const detail = stderr.trim().split('\n').at(-1) || failure.message
  const code = failure.code
  const unavailable = historical ? 'Historical data is unavailable' : 'Market Depth is not configured on this host'
  throw new MarketDepthError(code === 3 ? `${unavailable} (${detail})` : `Market depth: ${detail}`,
    code === 3 ? 503 : code === 4 ? 400 : code === 5 || /not found|no published|unknown/i.test(detail) ? 404 : 500)
}

export function isMarketDepthPath(pathname: string) {
  return pathname === MARKET_DEPTH_PREFIX || pathname.startsWith(`${MARKET_DEPTH_PREFIX}/`)
}

/** ISO-8601 instant or integer epoch nanoseconds -> epoch nanoseconds (as a decimal string). */
export function instantNs(value: string | null, name: string): bigint {
  if (value == null || value === '') throw new MarketDepthError(`${name} is required`, 400)
  const bounded = (ns: bigint) => {
    if (ns > INT64_MAX || ns < -INT64_MAX - 1n) throw new MarketDepthError(`${name} is out of range (64-bit epoch nanoseconds)`, 400)
    return ns
  }
  if (/^-?\d{1,20}$/.test(value)) return bounded(BigInt(value))
  // Date.parse normalizes impossible dates and interprets unzoned times on the server.
  const instant = /^(\d{4}-\d{2}-\d{2})T\d{2}:\d{2}(?::\d{2}(?:\.\d{1,9})?)?(?:Z|[+-]\d{2}:?\d{2})$/i.exec(value)
  const ms = Date.parse(value)
  if (!instant || Number.isNaN(ms) || new Date(instant[1]).toISOString().slice(0, 10) !== instant[1]) {
    throw new MarketDepthError(`${name} must be an ISO-8601 instant with a timezone or epoch nanoseconds`, 400)
  }
  const fraction = /\.(\d+)/.exec(value)?.[1] ?? ''
  const subMs = BigInt((fraction.slice(3) + '000000').slice(0, 6))   // digits beyond milliseconds, as ns
  return bounded(BigInt(ms) * 1_000_000n + subMs)
}

function alias(params: URLSearchParams) {
  const value = params.get('alias')
  if (!value || !ALIAS.test(value)) throw new MarketDepthError('alias is required (instrument alias)', 400)
  return value
}

function integer(params: URLSearchParams, name: string, fallback: number, min: number, max: number) {
  const raw = params.get(name)
  if (raw == null || raw === '') return fallback
  const value = Number(raw)
  if (!Number.isInteger(value) || value < min || value > max) throw new MarketDepthError(`${name} must be an integer in [${min}, ${max}]`, 400)
  return value
}

function decimal(params: URLSearchParams, name: string, fallback: number, min: number, max: number) {
  const raw = params.get(name)
  const value = raw == null || raw === '' ? fallback : Number(raw)
  if (!Number.isFinite(value) || value < min || value > max) throw new MarketDepthError(`${name} must be a number in [${min}, ${max}]`, 400)
  return value
}

function window(params: URLSearchParams, max: bigint) {
  const start = instantNs(params.get('start'), 'start')
  const end = instantNs(params.get('end'), 'end')
  if (end <= start) throw new MarketDepthError('end must be after start', 400)
  if (end - start > max) throw new MarketDepthError(`window too long (at most ${max / 3_600_000_000_000n} hours)`, 400)
  return { start, end }
}

const jsonl = (text: string) => text.split('\n').filter(Boolean).map((line) => JSON.parse(line))

type Job = {
  key: string; root: string; result: Promise<string>; controller: AbortController; clients: number
}
type JobKind = 'crypto-viewport' | 'archive-viewport' | 'crypto-calendar' | 'crypto-selection'
const jobs = new Map<JobKind, Job>()
const viewportCache = new Map<string, { expires: number; body: string }>()
const VIEWPORT_CACHE_MS = 30_000
const VIEWPORT_CACHE_ENTRIES = 6
const VIEWPORT_CACHE_MAX_BYTES = 1024 * 1024

function cachedViewport(key: string) {
  const hit = viewportCache.get(key)
  viewportCache.delete(key)
  if (hit && hit.expires > Date.now()) {
    viewportCache.set(key, hit)
    return hit.body
  }
}

async function sharedJob(kind: JobKind, root: string, args: string[], run: MarketDepthRunner, signal?: AbortSignal, cache = false) {
  const key = JSON.stringify([root, args])
  signal?.throwIfAborted()
  const hit = cache ? cachedViewport(key) : undefined
  if (hit !== undefined) return JSON.parse(hit)
  let job = jobs.get(kind)
  while (job?.controller.signal.aborted) {
    await job.result.catch(() => undefined)
    job = jobs.get(kind)
  }
  signal?.throwIfAborted()
  if (job && job.key !== key) {
    throw new MarketDepthError('Another Market Depth viewport is loading. Try again when it finishes.', 429)
  }
  if (!job) {
    const controller = new AbortController()
    const result = run(args, root, controller.signal).finally(() => jobs.delete(kind))
    job = { key, root, result, controller, clients: 0 }
    jobs.set(kind, job)
  }
  const active = job
  active.clients++
  const disconnect = () => {
    active.clients--
    if (!active.clients) active.controller.abort()
  }
  signal?.addEventListener('abort', disconnect, { once: true })
  try {
    const result = await active.result
    signal?.throwIfAborted()
    const data = JSON.parse(result)
    if (cache && data.progress?.ready && !data.progress.preparing && !data.trade_pending?.length && data.liquidity_status !== 'legacy' &&
        Buffer.byteLength(result) <= VIEWPORT_CACHE_MAX_BYTES) {
      viewportCache.set(key, { expires: Date.now() + VIEWPORT_CACHE_MS, body: result })
      if (viewportCache.size > VIEWPORT_CACHE_ENTRIES) viewportCache.delete(viewportCache.keys().next().value!)
    }
    return data
  } finally {
    signal?.removeEventListener('abort', disconnect)
    if (!signal?.aborted) active.clients--
  }
}

function historyDate(value: string | null, monthly: boolean) {
  const pattern = monthly ? /^\d{4}-\d{2}$/ : /^\d{4}-\d{2}-\d{2}$/
  const day = monthly ? `${value}-01` : value ?? ''
  const parsed = new Date(`${day}T00:00:00Z`)
  if (!value || !pattern.test(value) || !Number.isFinite(parsed.getTime()) || parsed.toISOString().slice(0, 10) !== day || day.startsWith('0000')) {
    throw new MarketDepthError(monthly ? 'Choose a valid month' : 'Choose a valid trading date', 400)
  }
  return day
}

async function readState(root: string, path: string) {
  try {
    return JSON.parse(await readFile(resolve(root, path), 'utf8'))
  } catch {
    return null
  }
}

function priceArgs(params: URLSearchParams) {
  if (!params.has('lowPrice') && !params.has('highPrice')) return []
  const low = decimal(params, 'lowPrice', NaN, -1e12, 1e12)
  const high = decimal(params, 'highPrice', NaN, -1e12, 1e12)
  if (low >= high) throw new MarketDepthError('Choose increasing price bounds', 400)
  return ['--low-price', String(low), '--high-price', String(high)]
}

const validCryptoListing = (value: string) => /^[a-z][a-z0-9-]*:[a-z0-9-]+:[^:\s]{1,125}$/.test(value) && ALIAS.test(value)

async function cryptoViewport(root: string, params: URLSearchParams, run: MarketDepthRunner, signal?: AbortSignal) {
  const instrument = params.get('instrument')
  const against = params.get('against')
  if (!instrument || !validCryptoListing(instrument) || against !== null && (!validCryptoListing(against) || against === instrument)) {
    throw new MarketDepthError('Choose a known crypto listing', 400)
  }
  const { start, end } = window(params, 31n * MAX_TRADE_WINDOW_NS)
  const method = params.get('method') ?? 'latest'
  const source = params.get('bookSource') ?? 'sampled'
  if (start < 0n || end > BigInt(Date.now() + 60_000) * 1_000_000n ||
      !['average', 'latest', 'maximum'].includes(method) || !['sampled', 'recorded'].includes(source) ||
      against !== null && end - start > MAX_TRADE_WINDOW_NS ||
      method === 'maximum' && end - start > 2n * MAX_TRADE_WINDOW_NS ||
      against !== null && (source !== 'sampled' || method === 'average' && end - start > 3_600_000_000_000n) ||
      source === 'recorded' && (end - start > 900_000_000_000n || method !== 'latest')) {
    throw new MarketDepthError('Choose a valid Market Depth range and aggregation', 400)
  }
  const args = ['crypto-viewport', '--instrument', instrument, '--start-ms', String(start / 1_000_000n),
    '--end-ms', String(end / 1_000_000n), '--method', method,
    '--trade-seconds', String(integer(params, 'tradeSeconds', 0, 0, 86400)), ...priceArgs(params)]
  if (source === 'recorded') args.push('--recorded')
  if (against) args.push('--against', against)
  const archived = end < BigInt(Date.now() - 600_000) * 1_000_000n
  return sharedJob('crypto-viewport', root, args, run, signal, archived && run === runMarketDepth)
}

async function historyRequest(root: string, route: string, params: URLSearchParams, run: MarketDepthRunner, signal?: AbortSignal) {
  const action = route.slice('/history/'.length)
  if (action === 'crypto-viewport') return cryptoViewport(root, params, run, signal)
  if (action === 'crypto-selection') {
    const instrument = params.get('instrument')
    if (!instrument || !validCryptoListing(instrument)) throw new MarketDepthError('Choose a known crypto listing', 400)
    const args = ['crypto-selection', '--instrument', instrument]
    if (params.has('from') || params.has('through')) {
      const first = historyDate(params.get('from'), false)
      const last = historyDate(params.get('through'), false)
      if (last < first || Date.parse(last) - Date.parse(first) >= 31 * 86_400_000) {
        throw new MarketDepthError('Choose up to 31 UTC dates', 400)
      }
      args.push('--from-date', first, '--through', last)
    }
    return sharedJob('crypto-selection', root, args, run, signal)
  }
  if (action === 'crypto-calendar') {
    const instrument = params.get('instrument')
    const month = params.get('month') ?? ''
    if (!instrument || !validCryptoListing(instrument) || !/^\d{4}-(0[1-9]|1[0-2])$/.test(month) || month < '1970-01') {
      throw new MarketDepthError('Choose a known crypto listing and UTC month', 400)
    }
    return sharedJob('crypto-calendar', root, ['crypto-calendar', '--instrument', instrument, '--month', month + '-01', '--prepared-only'], run, signal)
  }
  if (![
    'catalog',
    'progress',
    'calendar',
    'session',
    'best-quotes',
    'heatmap',
  ].includes(action)) throw new MarketDepthError('Unknown history endpoint', 404)
  const source = params.get('source') ?? 'depth_archive'
  if (!/^[a-z][a-z0-9_-]{0,47}$/.test(source)) throw new MarketDepthError('Invalid source', 400)
  const args = ['history', action, '--source', source]
  if (action === 'catalog' && params.get('selection') === '1') args.push('--selection')
  if (action === 'progress') {
    const [report, priority] = await Promise.all([
      readState(root, 'state/market_depth_preparation.json'),
      readState(root, 'state/market_depth_priority.json'),
    ])
    if (report && Object.keys(report.counts ?? {}).length === 1 && report.counts.heatmap) {
      if (report.current && Number.isSafeInteger(report.pid) && report.pid > 0) {
        try {
          process.kill(report.pid, 0)
        } catch (error) {
          if ((error as NodeJS.ErrnoException).code === 'ESRCH') report.current = null
        }
      }
      return { ...report, priority: priority ?? {} }
    }
    return JSON.parse(await run(args, root, signal))
  }
  const generation = params.get('archiveGeneration')
  if (generation !== null) {
    if (action !== 'heatmap' || !/^[a-f0-9]{64}$/.test(generation)) {
      throw new MarketDepthError('Invalid archive generation', 400)
    }
    args.push('--archive-generation', generation)
  }
  if (action !== 'catalog') {
    const contract = params.get('contract')
    if (!contract || !ALIAS.test(contract) || contract.startsWith('-')) throw new MarketDepthError('Choose a contract', 400)
    if (action === 'heatmap') {
      args.push('--contract', contract)
      if (params.has('from') || params.has('through')) {
        const first = historyDate(params.get('from'), false)
        const last = historyDate(params.get('through'), false)
        if (last < first) throw new MarketDepthError('The last trading date must be on or after the first', 400)
        args.push('--date', first, '--through', last)
      }
      if (params.has('start') || params.has('end')) {
        const start = instantNs(params.get('start'), 'start')
        const end = instantNs(params.get('end'), 'end')
        if (end <= start) throw new MarketDepthError('end must be after start', 400)
        args.push('--start-ns', String(start), '--end-ns', String(end))
      }
      if (params.get('numeric') === '1') {
        args.push('--numeric', ...priceArgs(params))
        return sharedJob('archive-viewport', root, args, run, signal)
      }
      return JSON.parse(await run(args, root, signal))
    }
    const range = action === 'calendar' && (params.has('from') || params.has('through'))
    const monthly = action === 'calendar' && !range
    args.push('--contract', contract, '--date', historyDate(params.get(monthly ? 'month' : range ? 'from' : 'date'), monthly))
    if (range) args.push('--through', historyDate(params.get('through'), false))
  }
  return JSON.parse(await run(args, root, signal))
}

export async function handleMarketDepth(root: string, method: string, pathname: string, params: URLSearchParams,
  run: MarketDepthRunner = runMarketDepth, signal?: AbortSignal) {
  const route = pathname.slice(MARKET_DEPTH_PREFIX.length) || '/'
  if (method !== 'GET') throw new MarketDepthError('Method not allowed', 405)
  if (route.startsWith('/history/')) return historyRequest(root, route, params, run, signal)
  if (route === '/status' || route === '/') {
    return await readState(root, SUMMARY) ?? { status: 'not_collected' }
  }
  if (route === '/instruments') {
    const args = ['instruments']
    for (const name of ['alias', 'symbol']) {
      const value = params.get(name)
      if (value != null) {
        if (!ALIAS.test(value)) throw new MarketDepthError(`invalid ${name}`, 400)
        args.push(`--${name}`, value)
      }
    }
    return { instruments: jsonl(await run(args, root, signal)) }
  }
  if (route === '/bars') {
    const { start, end } = window(params, MAX_BAR_WINDOW_NS)
    const interval = integer(params, 'interval', 60, 1, 86_400)
    const step = BigInt(interval) * 1_000_000_000n
    const bucket = (ns: bigint) => (ns - ((ns % step + step) % step)) / step
    if (bucket(end - 1n) - bucket(start) + 1n > MAX_BAR_BUCKETS) {
      throw new MarketDepthError('Choose an interval with at most 10,000 bars', 400)
    }
    const out = JSON.parse(await run(['bars', '--alias', alias(params), '--start-ns', String(start), '--end-ns', String(end),
      '--interval', String(interval)], root, signal))
    return out
  }
  if (route === '/trades') {
    const { start, end } = window(params, MAX_TRADE_WINDOW_NS)
    const limit = integer(params, 'limit', 10_000, 1, MAX_TRADE_ROWS)
    const rows = jsonl(await run(['events', '--alias', alias(params), '--start-ns', String(start), '--end-ns', String(end),
      '--types', 'TRADE', 'DIRECT_TRADE', '--limit', String(limit + 1), '--columns', 'timestamp_ns', 'sequence', 'price_ticks',
      'quantity', 'is_bid_aggressor', 'aggressor_order_id', 'passive_order_id'], root, signal))
    return { trades: rows.slice(0, limit), truncated: rows.length > limit }
  }
  if (route === '/book') {
    const at = instantNs(params.get('at'), 'at')
    const levels = integer(params, 'levels', 20, 1, 500)
    return JSON.parse(await run(['book', '--alias', alias(params), '--at-ns', String(at), '--levels', String(levels)], root, signal))
  }
  throw new MarketDepthError(`Unknown market depth endpoint: ${route}`, 404)
}
