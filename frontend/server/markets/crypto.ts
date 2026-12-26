import { trustedLocalPlugins } from '../plugins/config.ts'
import { LiveDepthHistory } from './liveDepth.ts'
import type { LiveDepthReading } from '../../shared/lib/liveDepth.ts'
import { spawn, type ChildProcess } from 'node:child_process'
import { mkdirSync, mkdtempSync, readFileSync, renameSync, rmSync, writeFileSync } from 'node:fs'
import { dirname, resolve } from 'node:path'
import { createConnection, type Socket } from 'node:net'
import { createInterface } from 'node:readline'
import { randomUUID } from 'node:crypto'
import { python, startPython } from '../infra/pythonCli.ts'
import { PythonWorker, PythonWorkerError } from '../infra/pythonWorker.ts'
import { HttpRequestError } from '../infra/httpRequest.ts'
import { setting } from '../infra/env.ts'
import { fileStamp } from '../infra/fileStamp.ts'
import { commitMarker } from '../storage/storagePaths.ts'

const assets = ['BTC', 'ETH', 'HYPE']
const ranges = ['1d', '7d', '30d', '1y']

async function runCryptoPython(args: string[], cwd: string, timeout: number, signal: AbortSignal) {
  const { result } = startPython(cwd, args, {
    timeout, signal, maxBuffer: 8 * 1024 * 1024,
    env: { ...process.env, OPENBLAS_NUM_THREADS: '1', OMP_NUM_THREADS: '1' },
  })
  const { failure, stdout, stderr } = await result
  if (!failure) return stdout
  if (signal.aborted) throw new CryptoQueryFailure(499, 'The crypto request was cancelled.')
  const invalidDepth = stderr.trim().split('\n').at(-1)?.match(/^Invalid depth request: (.*)$/)
  if (invalidDepth) throw new CryptoQueryFailure(400, invalidDepth[1])
  if (/storage\.locks\.LockTimeout:/.test(stderr)) throw new CryptoQueryFailure(503, 'Crypto storage is busy. Try again shortly.')
  if (/storage\.engine\.StorageUnavailable:|\[Errno 5\] Input\/output error|duckdb\.IOException:/.test(stderr)) {
    throw new CryptoQueryFailure(503, 'Crypto storage is unavailable. Check collection status in Administration.')
  }
  if (failure.killed) throw new CryptoQueryFailure(504, 'The crypto query timed out. Try a shorter range.')
  throw failure
}
type CryptoRunner = (args: string[], cwd: string, signal: AbortSignal) => Promise<string>
const runPython: CryptoRunner = (args, cwd, signal) => runCryptoPython(args, cwd, 30_000, signal)
const runResearch: CryptoRunner = (args, cwd, signal) => runCryptoPython(args, cwd, 90_000, signal)

export async function cryptoRequest(root: string, method: string, params: URLSearchParams, run = runPython, catalog: Listing[] = [], signal?: AbortSignal) {
  if (method !== 'GET') return { status: 405, data: { error: 'Crypto market data supports GET only' } }
  const instrument = params.get('instrument')
  const asset = instrument ?? params.get('asset') ?? 'BTC'
  const range = params.get('range') ?? '1d'
  const view = params.get('view') ?? 'all'
  const known = instrument ? catalog.some(item => item.id === instrument)
    : assets.includes(asset) || catalog.some(item => item.base === asset)
  if (!known || !ranges.includes(range) || !['all', 'overview', 'prices'].includes(view)) {
    return { status: 400, data: { error: 'Unknown crypto asset or chart range' } }
  }
  return queryCrypto(root, ['-m', 'backend.markets.crypto.api', asset, range, ...(view === 'all' ? [] : [view])], run, 20_000, signal)
}

export async function derivativeRequest(root: string, method: string, params: URLSearchParams, catalog: Listing[], run = runResearch, signal?: AbortSignal) {
  if (method !== 'GET') return { status: 405, data: { error: 'Crypto research supports GET only' } }
  const instrument = params.get('instrument')
  const asset = params.get('asset')
  const range = params.get('range') ?? '1d'
  const known = instrument ? catalog.some(item => item.id === instrument && item.market === 'perp')
    : !asset || assets.includes(asset) || catalog.some(item => item.base === asset || item.symbol === asset)
  if (!known || !ranges.includes(range)) {
    return { status: 400, data: { error: 'Unknown perpetual market or research range' } }
  }
  return queryCrypto(root, ['-m', 'backend.markets.crypto.derivatives', range, instrument ?? asset ?? ''], run, 30_000, signal)
}

class CryptoQueryFailure extends Error {
  readonly status: number

  constructor(status: number, message: string) {
    super(message)
    this.status = status
  }
}

const researchSections = ['network', 'stablecoins', 'defi', 'assets']
type Query = {
  expires: number
  result: Promise<unknown>
  controller: AbortController
  waiters: number
}
const cryptoQueries = new Map<string, Query>()
type QueryLane = 'interactive' | 'history' | 'flow' | 'depth'
const queryLimits: Record<QueryLane, number> = { interactive: 2, history: 1, flow: 1, depth: 2 }
const activeQueries: Record<QueryLane, number> = { interactive: 0, history: 0, flow: 0, depth: 0 }

const depthModule = 'backend.markets.market_depth.crypto_aggregate_api'
type DepthFx = Record<string, [stamp: number, bid: number, ask: number]>
type DepthReader = { worker: PythonWorker; busy: boolean }
const depthReaders = new Map<string, { live: DepthReader[]; history: DepthReader[] }>()

export function stopDepthWorkers() {
  for (const { live, history } of depthReaders.values()) {
    for (const { worker } of [...live, ...history]) worker.stop()
  }
  depthReaders.clear()
}
process.once('exit', stopDepthWorkers)

async function runDepth(args: string[], root: string, signal: AbortSignal, liveFx?: DepthFx) {
  let readers = depthReaders.get(root)
  if (!readers) {
    const reader = (): DepthReader => ({
      worker: new PythonWorker({
        cwd: root, args: ['-m', depthModule, '--serve'], timeout: 90_000, idle: 60_000,
        env: { ...process.env, OPENBLAS_NUM_THREADS: '1', OMP_NUM_THREADS: '1' },
      }),
      busy: false,
    })
    readers = { live: [reader(), reader()], history: [reader(), reader()] }
    depthReaders.set(root, readers)
  }
  const lane = args[2] === 'history' ? readers.history : readers.live
  const reader = lane.find(entry => !entry.busy)
  if (!reader) throw new CryptoQueryFailure(503, 'Crypto queries are busy. Try again shortly.')
  reader.busy = true
  try {
    return await reader.worker.request('depth', { argv: args.slice(2), liveFx }, signal)
  } catch (error) {
    if (signal.aborted) throw new CryptoQueryFailure(499, 'The crypto request was cancelled.')
    if (error instanceof HttpRequestError) throw new CryptoQueryFailure(503, error.message)
    if (error instanceof PythonWorkerError) {
      if (error.kind === 'invalid') throw new CryptoQueryFailure(400, error.message)
      if (error.message.includes('exceeded')) throw new CryptoQueryFailure(504, 'The crypto query timed out. Try a shorter range.')
    }
    throw error
  } finally {
    reader.busy = false
  }
}

const parseCryptoOutput = (output: unknown): unknown => typeof output === 'string' ? JSON.parse(output) : output

async function queryCrypto(root: string, args: string[], run: CryptoRunner | typeof runDepth, ttl: number, signal?: AbortSignal, version = '', liveFx?: DepthFx) {
  if (signal?.aborted) return { status: 499, data: { error: 'The crypto request was cancelled.' } }
  if (run !== runPython && run !== runResearch && run !== runDepth) {
    return { status: 200, data: parseCryptoOutput(await run(args, root, signal ?? new AbortController().signal)) }
  }
  const key = JSON.stringify([root, version, ...args])
  const failure = (error: unknown) => {
    if (error instanceof CryptoQueryFailure) return { status: error.status, data: { error: error.message } }
    throw error
  }
  const now = Date.now()
  for (const [id, entry] of cryptoQueries) {
    if (entry.expires <= now) cryptoQueries.delete(id)
  }
  async function response(entry: Query) {
    entry.waiters++
    const cancel = () => {
      entry.waiters--
      if (entry.waiters === 0 && entry.expires === Infinity && cryptoQueries.get(key) === entry) {
        cryptoQueries.delete(key)
        entry.controller.abort()
      }
    }
    signal?.addEventListener('abort', cancel, { once: true })
    try {
      return await entry.result.then(data => ({ status: 200, data }), failure)
    } finally {
      signal?.removeEventListener('abort', cancel)
      if (!signal?.aborted) entry.waiters--
    }
  }
  const cached = cryptoQueries.get(key)
  if (cached) return response(cached)
  const lane: QueryLane = args[1] === 'backend.markets.crypto.flow_api' ? 'flow'
    : args[1] === depthModule && args[2] === 'history' ? 'depth'
    : (args[1] === 'backend.markets.crypto.derivatives' && (!args[3] || ['30d', '1y'].includes(args[2])))
      || (args[1] === 'backend.markets.crypto.api' && ['30d', '1y'].includes(args[3]))
      ? 'history' : 'interactive'
  if (activeQueries[lane] >= queryLimits[lane]) {
    return { status: 503, data: { error: 'Crypto queries are busy. Try again shortly.' } }
  }
  if (cryptoQueries.size >= 24) {
    const expiredFirst = [...cryptoQueries].find(([, entry]) => Number.isFinite(entry.expires))
    if (expiredFirst) cryptoQueries.delete(expiredFirst[0])
  }
  activeQueries[lane]++
  const controller = new AbortController()
  const entry: Query = {
    expires: Infinity,
    controller,
    waiters: 0,
    result: (run === runDepth ? runDepth(args, root, controller.signal, liveFx) : run(args, root, controller.signal)).then(output => {
      const result = parseCryptoOutput(output)
      entry.expires = Date.now() + ttl
      return result
    }).catch(error => {
      if (cryptoQueries.get(key) === entry) cryptoQueries.delete(key)
      throw error
    }).finally(() => {
      activeQueries[lane]--
    }),
  }
  cryptoQueries.set(key, entry)
  return response(entry)
}

export async function cryptoResearchRequest(root: string, method: string, params: URLSearchParams, run = runPython, signal?: AbortSignal) {
  if (method !== 'GET') return { status: 405, data: { error: 'Crypto research supports GET only' } }
  const section = params.get('section') ?? 'network'
  const period = params.get('period') ?? '1y'
  const rest = ['entity', 'metric', 'compare', 'kind'].map(key => [key, params.get(key) ?? ''] as const)
  if (!researchSections.includes(section) || !['90d', '1y', '3y', 'all'].includes(period) ||
      rest.some(([, value]) => !/^[\p{L}\p{N}: _.()+&/–-]{0,100}$/u.test(value) || value.startsWith('-'))) {
    return { status: 400, data: { error: 'Unknown crypto research selection' } }
  }
  const args = ['-m', 'backend.markets.crypto.research_api', section, '--period', period,
    ...rest.map(([name, value]) => `--${name}=${value}`)]
  const version = ['stablecoins', 'network', 'assets'].includes(section) && run === runPython
    ? await fileStamp(await commitMarker(process.env.SR_RUNTIME_ROOT || root, 'crypto_research'))
    : undefined
  return queryCrypto(root, args, run, 60_000, signal, version)
}

export async function cryptoOptionsRequest(root: string, method: string, params: URLSearchParams, run = runPython, signal?: AbortSignal) {
  if (method !== 'GET') return { status: 405, data: { error: 'Crypto options supports GET only' } }
  const asset = params.get('asset') ?? 'BTC'
  const style = params.get('style') ?? 'inverse'
  const snapshot = params.get('snapshot')
  const day = params.get('day')
  const hours = params.get('hours') ?? '24'
  const view = params.get('view') ?? 'all'
  const parsedDay = day && /^20\d{2}-\d{2}-\d{2}$/.test(day) ? Date.parse(day) : NaN
  if (!['BTC', 'ETH'].includes(asset) || !['inverse', 'linear'].includes(style) ||
      !['all', 'chain', 'volatility', 'trades'].includes(view) || !['1', '24', '168'].includes(hours) || (snapshot !== null && !/^\d{13}$/.test(snapshot)) ||
      (day !== null && (!Number.isFinite(parsedDay) || new Date(parsedDay).toISOString().slice(0, 10) !== day))) {
    return { status: 400, data: { error: 'Unknown options asset, settlement or observation window' } }
  }
  const args = ['-m', 'backend.markets.crypto.options_api', asset, style, '--hours', hours]
  if (view !== 'all') args.push('--view', view)
  if (snapshot !== null) args.push('--snapshot', snapshot)
  if (day !== null) args.push('--trade-day', day)
  return queryCrypto(root, args, run, 30_000, signal)
}

export async function flowRequest(root: string, method: string, params: URLSearchParams, catalog: Listing[], run = runResearch, signal?: AbortSignal) {
  if (method !== 'GET') return { status: 405, data: { error: 'Crypto research supports GET only' } }
  const id = params.get('instrument')
  const window = params.get('window') ?? '1h'
  const times = ['end', 'start', 'stop'].map(key => params.get(key))
  if (!id || !catalog.some(item => item.id === id) || !['1h', '6h', '24h'].includes(window) ||
      times.some(time => time !== null && !/^2[0-9]{3}-[0-9]{2}-[0-9]{2}T[0-9:.]+Z$/.test(time)) ||
      times.some(time => time !== null && !Number.isFinite(Date.parse(time)))) {
    return { status: 400, data: { error: 'Choose a known crypto listing and valid research window' } }
  }
  const args = ['-m', 'backend.markets.crypto.flow_api', id, window]
  const [end, start, stop] = times
  if (end) args.push('--end', end)
  if (params.get('heatmap') === '1') {
    args.push('--heatmap')
    if (start) args.push('--left', start)
    if (stop) args.push('--right', stop)
  } else if (params.get('compare') === '1') {
    args.push('--compare')
  }
  return queryCrypto(root, args, run, 15_000, signal)
}

export async function aggregateDepthRequest(root: string, method: string, params: URLSearchParams, socket: string | undefined, signal?: AbortSignal, depthFx?: () => DepthFx) {
  const fail = (error: string, status = 400) => ({ status, data: { error } })
  if (method !== 'GET') return fail('Aggregate depth supports GET only', 405)
  const view = params.get('view') ?? 'history'
  const asset = params.get('asset') ?? 'BTC'
  const token = /^[A-Za-z0-9._:@/+!-]{1,160}$/
  const mode = params.get('mode') ?? 'relative'
  const adjustment = params.get('adjustment') ?? 'proportional'
  const reference = params.get('reference')
  const bucket = params.get('bucket') ?? '5'
  const maxAge = params.get('freshness') ?? '10000'
  const args = ['-m', depthModule, view, `--asset=${asset}`]
  if (!['catalog', 'live', 'history'].includes(view) || !/^[A-Za-z0-9._-]{1,32}$/.test(asset) ||
      !['absolute', 'relative', 'basis'].includes(mode) || !['additive', 'proportional'].includes(adjustment) ||
      (reference !== null && !token.test(reference)) ||
      !/^\d{0,7}(?:\.\d{1,8})?$/.test(bucket) || Number(bucket) < 1e-8 || Number(bucket) > 1e6 ||
      !/^\d{4,5}$/.test(maxAge) || Number(maxAge) < 1000 || Number(maxAge) > 30000) return fail('Invalid aggregate depth settings')

  args.push(`--mode=${mode}`, `--adjustment=${adjustment}`, `--bucket=${bucket}`, `--freshness=${maxAge}`)
  if (reference) args.push(`--reference=${reference}`)
  for (const [name, allowed] of [['instrument', null], ['quote', null],
    ['market', ['spot', 'perp', 'future']], ['exchange', ['binance', 'kraken', 'hyperliquid', 'coinbase', 'bitstamp', 'okx']]] as const) {
    const values = [...new Set(params.getAll(name))].sort()
    if (values.length > 24 || values.some(value => !token.test(value) || (allowed && !(allowed as readonly string[]).includes(value)))) {
      return fail('Invalid aggregate depth filters')
    }
    for (const value of values) args.push(`--${name}=${value}`)
  }
  if (params.get('legacy') === '1') args.push('--allow-legacy')
  if (view === 'live' && socket) args.push(`--socket=${socket}`)
  if (view === 'history') {
    const at = Number(params.get('at'))
    const step = Number(params.get('step') ?? '30000')
    const count = Number(params.get('count') ?? '1')
    const recorded = params.get('recorded') === '1'
    const detail = params.get('detail') === '1'
    if (![at, step, count].every(Number.isSafeInteger) || at < 30000 || at > Date.now() ||
        count < 1 || count > 24 || step < 5000 || step > 604800000 || at - (count - 1) * step <= 30000 ||
        (detail && count > 16) || (recorded && (count - 1) * step > 900000)) return fail('Invalid aggregate depth history page')
    args.push(`--at=${at}`, `--step=${step}`, `--count=${count}`)
    if (recorded) args.push('--recorded')
    if (detail) args.push('--detail')
  }
  return queryCrypto(root, args, runDepth, view === 'live' ? 1000 : view === 'history' ? 120_000 : 30_000, signal, '', view === 'live' ? depthFx?.() : undefined)
}

type Listing = {
  id: string
  active: boolean
  defaultCollect: boolean
  defaultFlow?: boolean
  exchange: string
  base: string
  market?: string
  quote?: string
  symbol?: string
}
type Selection = Record<string, { collect?: boolean; backfill?: boolean; trades?: boolean; book?: boolean }>

export function cryptoFeed(root: string) {
  let catalog: Listing[] = []
  let live: Record<string, unknown> = {}
  let usdSpots = new Set<string>()
  function depthFx(): DepthFx {
    const quotes: DepthFx = {}
    if (!feed) return quotes
    for (const [id, value] of Object.entries(live)) {
      if (!usdSpots.has(id) || !value || typeof value !== 'object') continue
      const { quoteAt, bid, ask } = value as { quoteAt?: number; bid?: number; ask?: number }
      if (typeof quoteAt === 'number' && Number.isSafeInteger(quoteAt) &&
          typeof bid === 'number' && Number.isFinite(bid) &&
          typeof ask === 'number' && Number.isFinite(ask)) {
        quotes[id] = [quoteAt, bid, ask]
      }
    }
    return quotes
  }
  let flow: Record<string, { diagnostics?: LiveDepthReading | null }> = {}
  const depthHistory = new LiveDepthHistory()
  const snapshotListeners = new Set<(market: Record<string, unknown>, depth: Record<string, unknown>) => void>()
  function subscribeSnapshots(listener: (market: Record<string, unknown>, depth: Record<string, unknown>) => void) {
    snapshotListeners.add(listener)
    return () => {
      snapshotListeners.delete(listener)
    }
  }
  function notifySnapshots(market: Record<string, unknown>, depth: Record<string, unknown>) {
    for (const listener of snapshotListeners) listener(market, depth)
  }
  // Each collector process publishes its own exchanges.
  const sources = new Map<string, { live: Record<string, unknown>; flow: typeof flow }>()
  let feed: Socket | undefined
  let socketPath: string | undefined
  const plugins = trustedLocalPlugins(root)
  const aggregateSocket = () => socketPath
  const bookSocket = () => plugins ? aggregateSocket() : undefined
  const path = resolve(root, 'state', 'crypto_selection.json')

  const selection = (): Selection => {
    try {
      return JSON.parse(readFileSync(path, 'utf8'))
    } catch (error) {
      if ((error as NodeJS.ErrnoException).code === 'ENOENT') return {}
      throw error
    }
  }

  const enabled = setting(root, 'SR_CRYPTO_LIVE') === '1'

  function receive(line: string) {
    const packet = JSON.parse(line)
    if (packet.catalog) {
      catalog = packet.catalog
      usdSpots = new Set(catalog.filter(item => item.active && item.market === 'spot' && item.quote === 'USD').map(item => item.id))
    }
    if (typeof packet.source !== 'string') return
    sources.set(packet.source, { live: packet.live, flow: packet.flow })
    live = Object.assign({}, ...[...sources.values()].map(source => source.live))
    flow = Object.assign({}, ...[...sources.values()].map(source => source.flow))
    depthHistory.record(flow)
    notifySnapshots(live, flow)
  }

  function start() {
    // With SR_CRYPTO_SOCKET the collector is a separate service, and restarting this server leaves it running.
    const service = setting(root, 'SR_CRYPTO_SOCKET')
    let stopped = false
    let child: ChildProcess | undefined
    let restart: NodeJS.Timeout | undefined
    let reconnect: NodeJS.Timeout | undefined
    let directory: string | undefined
    const cleanup = () => {
      if (directory) rmSync(directory, { recursive: true, force: true })
      directory = undefined
      socketPath = undefined
    }
    const launch = () => {
      child = spawn(python(root), ['-m', 'backend.markets.crypto.collector'], {
        cwd: root,
        env: { ...process.env, SR_CRYPTO_SOCKET: socketPath },
        stdio: ['ignore', 'inherit', 'inherit'],
      })
      child.once('error', error => console.error('[crypto]', error.message))
      child.once('close', () => {
        child = undefined
        if (stopped) cleanup()
        else restart = setTimeout(launch, 5000)
      })
    }
    const attach = () => {
      const connection = createConnection(socketPath!)
      const lines = createInterface({ input: connection })
      connection.once('connect', () => {
        feed = connection
        connection.write('{"version":1,"op":"snapshots"}\n')
      })
      // A missing or refusing socket is retried after the close event.
      connection.on('error', () => {})
      lines.on('error', () => {})
      lines.on('line', line => {
        try {
          receive(line)
        } catch {
          console.warn('[crypto] invalid feed message')
        }
      })
      connection.once('close', () => {
        lines.close()
        if (feed === connection) {
          feed = undefined
          sources.clear()
          flow = {}
          notifySnapshots({}, {})
          depthHistory.clear()
        }
        if (!stopped) reconnect = setTimeout(attach, 1000)
      })
      detach = () => connection.destroy()
    }
    let detach = () => {}
    function stop() {
      stopped = true
      clearTimeout(restart)
      clearTimeout(reconnect)
      detach()
      if (child) child.kill()
      else cleanup()
      process.off('exit', stop)
    }
    if (!process.env.SR_TEST_MODE && enabled) {
      if (service) {
        socketPath = service
      } else {
        directory = mkdtempSync('/tmp/sr-crypto-')
        socketPath = resolve(directory, 'feed')
        launch()
      }
      attach()
      process.once('exit', stop)
    }
    return stop
  }

  function request(endpoint: string, method: string, params: URLSearchParams, body: Record<string, unknown>) {
    if (method === 'GET') {
      if (endpoint === 'catalog') {
        const settings = selection()
        const id = params.get('instrument')
        const flowOnly = params.get('scope') === 'flow'
        const listings = flowOnly ? catalog.filter(item => item.id === id || item.defaultFlow ||
          settings[item.id]?.book || settings[item.id]?.trades)
          : id ? catalog.filter(item => item.id === id) : catalog
        const selected = id || flowOnly
          ? Object.fromEntries(listings.filter(item => settings[item.id]).map(item => [item.id, settings[item.id]]))
          : settings
        return { status: 200, data: { listings, selection: selected, ready: catalog.length > 0, enabled } }
      }
      if (endpoint === 'flow-live') {
        const id = params.get('instrument') ?? ''
        if (params.get('history') === '1') return { status: 200, data: { points: depthHistory.get(id) } }
        return { status: 200, data: flow[id] ?? {} }
      }
      if (endpoint === 'live') {
        const id = params.get('instrument')
        return { status: 200, data: id ? live[id] ?? {} : live }
      }
    }
    if (method !== 'POST' || !['selection', 'flow-selection'].includes(endpoint)) {
      return { status: 405, data: { error: 'Unsupported Crypto request' } }
    }
    if (!enabled) return { status: 503, data: { error: 'Live crypto collection is disabled. Turn it on in Settings > Application settings and restart the web service.' } }
    const { id, collect, backfill, trades, book } = body
    const item = catalog.find(listing => listing.id === id)
    const highFrequency = endpoint === 'flow-selection'
    const flags = highFrequency ? { trades, book } : { collect, backfill }
    if (!item || Object.values(flags).some(value => typeof value !== 'boolean') ||
        (!item.active && Object.values(flags).some(Boolean))) {
      return { status: 400, data: { error: 'Choose a known trading instrument and valid collection settings' } }
    }
    const settings = selection()
    settings[item.id] = highFrequency
      ? { ...settings[item.id], trades: trades as boolean, book: book as boolean }
      : { ...settings[item.id], collect: collect as boolean, backfill: backfill as boolean }
    const eligible = catalog.filter(listing => listing.active && listing.exchange === item.exchange)
    if (highFrequency && (trades || book) && eligible.filter(listing =>
      (settings[listing.id]?.trades ?? listing.defaultFlow) ||
      (settings[listing.id]?.book ?? listing.defaultFlow)).length > 24) {
      return { status: 400, data: { error: 'Order flow collection supports up to 24 active listings per exchange' } }
    }
    if (!highFrequency && item.exchange === 'hyperliquid' && collect && eligible.filter(listing =>
      settings[listing.id]?.collect ?? listing.defaultCollect).length > 450) {
      return { status: 400, data: { error: 'Hyperliquid live collection supports up to 450 selected listings' } }
    }
    const temporary = `${path}.${randomUUID()}.tmp`
    mkdirSync(dirname(path), { recursive: true })
    try {
      writeFileSync(temporary, JSON.stringify(settings))
      renameSync(temporary, path)
    } finally {
      rmSync(temporary, { force: true })
    }
    return { status: 200, data: { selection: settings } }
  }

  return { start, request, subscribeSnapshots, bookSocket, aggregateSocket, depthFx, catalog: () => catalog }
}
