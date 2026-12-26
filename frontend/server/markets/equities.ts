import { readFile, rename, writeFile } from 'node:fs/promises'
import { join } from 'node:path'
import type { IncomingMessage } from 'node:http'
import { fileStamp } from '../infra/fileStamp.ts'
import { isPrivateAddress } from '../infra/env.ts'
import { isCrossOrigin, readJsonBody } from '../infra/httpRequest.ts'
import { startPython } from '../infra/pythonCli.ts'
import { commitMarker } from '../storage/storagePaths.ts'

type Response = { status: number; body: unknown }
let marketCache: { root: string; equityCommit: string | null; expires: number; snapshot: Promise<Response | undefined>; refresh?: Promise<Response> } | undefined

const valuationVersion = 2
const cacheFile = (root: string) => join(root, 'state', 'equity_market_overview.json')

let directory: { root: string; stamp: string; result: Promise<Response> } | undefined

async function equityDirectory(root: string) {
  // The unfiltered directory uses configuration only. Changing a config refreshes
  // the cache, while repeat visits and concurrent clients share one Python call.
  const inputs = ['equities.json', 'equity_research.json', 'equity_universe.json']
  const stamp = (await Promise.all(inputs.map(name => fileStamp(join(root, 'config', name))))).join('|')
  if (directory?.root === root && directory.stamp === stamp) return directory.result
  const result = runEquities(root, 'instruments', {}).then(response => {
    if (response.status !== 200 && directory?.result === result) directory = undefined
    return response
  })
  directory = { root, stamp, result }
  return result
}

async function equityCommit(root: string): Promise<string | null> {
  const marker = await commitMarker(root, 'equities')
  return readFile(marker, 'utf8').then(value => value.trim()).catch(() => null)
}

async function readSnapshot(root: string, commit: string | null): Promise<Response | undefined> {
  try {
    const { equity_commit = null, valuation_version, ...body } = JSON.parse(await readFile(cacheFile(root), 'utf8'))
    if (equity_commit === commit && valuation_version === valuationVersion && typeof body.generated_at === 'string') return { status: 200, body }
  } catch {
    // The first successful worker also initializes the on-disk snapshot.
  }
}
type Lookback = [count: number, percentile: number | null, rank: number | null, high: number, low: number]
type ProjectedPoint = Record<string, unknown> & { lookbacks?: Record<string, Lookback> }
type VolatilityProjection = {
  equity_commit?: string | null
  expected: string
  lookbacks?: number[]
  instruments: Array<{ id: string; enabled: boolean; volatility?: ProjectedPoint | null }>
  history: Record<string, ProjectedPoint[]>
}
let volatilityCache: { root: string; stamp: string; read: Promise<VolatilityProjection | null> } | undefined

async function readVolatilityProjection(root: string) {
  const file = join(root, 'state', 'equity_volatility_charts.json')
  const stamp = await fileStamp(file)
  if (volatilityCache?.root !== root || volatilityCache.stamp !== stamp) {
    volatilityCache = { root, stamp, read: readFile(file, 'utf8')
      .then(data => JSON.parse(data) as VolatilityProjection).catch(() => null) }
  }
  const [data, commit] = await Promise.all([volatilityCache.read, equityCommit(root)])
  return (data?.equity_commit ?? null) === commit ? data : null
}

function volatilityPoint({ lookbacks, ...point }: ProjectedPoint, percentile: string, rank: string) {
  if (!lookbacks) return point
  const [percentile_count, iv_percentile] = lookbacks[percentile]
  const [rank_count, , iv_rank, iv_high, iv_low] = lookbacks[rank]
  return { ...point, percentile_count, iv_percentile, rank_count, iv_rank, iv_high, iv_low }
}

async function projectedVolatility(root: string, params: Record<string, string>): Promise<Response | undefined> {
  const percentile = params.percentile ?? '252'
  const rank = params.rank ?? '252'
  const data = await readVolatilityProjection(root)
  if (!data) return
  const allowed = (data.lookbacks ?? [252]).map(String)
  if (!allowed.includes(percentile) || !allowed.includes(rank)) return
  const ids = [...new Set(params.ids?.split(',') ?? [])]
  if (ids.length > 5) return
  const instruments = ids.length ? ids.map(id => data.instruments.find(row => row.id === id)) :
    data.instruments.filter(row => row.enabled)
  if (instruments.some(row => row === undefined)) return
  const rows = instruments.map(row => row?.volatility ? {
    ...row, volatility: { ...volatilityPoint(row.volatility, percentile, rank), percentile_days: Number(percentile), rank_days: Number(rank) }
  } : row)
  const history = Object.fromEntries(ids.map(id => [id, (data.history[id] ?? []).map(point => volatilityPoint(point, percentile, rank))]))
  return { status: 200, body: { expected: data.expected, instruments: rows, history } }
}

async function withPublishedVolatility(root: string, result: Response): Promise<Response> {
  const body = result.body as { instruments?: Array<{ id: string; volatility?: ProjectedPoint }> } | null
  if (result.status !== 200 || !Array.isArray(body?.instruments)) return result
  const published = await readVolatilityProjection(root)
  if (!published) return result
  const summaries = new Map(published.instruments.map(row => [row.id, row.volatility]))
  const instruments = body.instruments.map(row => {
    const latest = summaries.get(row.id)
    if (!latest || String(latest.date) < String(row.volatility?.date ?? '')) return row
    return { ...row, volatility: volatilityPoint(latest, '252', '252') }
  })
  return { status: 200, body: { ...body, instruments } }
}

const parameters: Record<string, Set<string>> = {
  collection: new Set(),
  options: new Set(['id', 'at', 'compare']),
  etfs: new Set(['symbol', 'date', 'compare', 'view']),
  ownership: new Set(['view', 'id', 'q', 'cik', 'cusip', 'manager', 'period', 'compare', 'page', 'change', 'code']),
  market: new Set(),
  'index-breadth': new Set(['symbol']),
  earnings: new Set(['id', 'from', 'to']),
  'earnings/refresh': new Set(['id', 'periodEnd']),
  volatility: new Set(['ids', 'percentile', 'rank']),
  manage: new Set(),
  live: new Set(['id']),
  research: new Set(['id', 'asOf']),
  'valuation-history': new Set(['id']),
  peers: new Set(['id']),
  instruments: new Set(['q', 'kind', 'page', 'coverage']),
  instrument: new Set(['id', 'interval', 'series', 'days']),
  'instrument/refresh': new Set(['id', 'interval', 'series', 'days'])
}

export async function equitiesResponse(root: string, url: URL, method?: string, request?: IncomingMessage, signal?: AbortSignal): Promise<Response> {
  const endpoint = url.pathname.slice('/api/equities/'.length)
  const refreshing = endpoint === 'instrument/refresh' || endpoint === 'earnings/refresh'
  const writes = refreshing || endpoint === 'manage'
  if (method !== (writes ? 'POST' : 'GET')) {
    return { status: 405, body: { error: 'Method not allowed' } }
  }
  const allowed = Object.hasOwn(parameters, endpoint) ? parameters[endpoint] : undefined
  if (!allowed) return { status: 404, body: { error: 'Equities endpoint not found' } }
  const params: Record<string, string> = {}
  let payload: Record<string, unknown> = params
  if (writes) {
    if (!request || !isPrivateAddress(request.socket.remoteAddress) || isCrossOrigin(request.headers)) {
      return { status: 403, body: { error: 'Equity actions are restricted to the dashboard network' } }
    }
    payload = await readJsonBody(request)
  }
  const entries = refreshing ? Object.entries(payload) : url.searchParams
  for (const [key, value] of entries) {
    if (!allowed.has(key) || key in params || typeof value !== 'string' || value.length > (key === 'ids' ? 324 : 200)) {
      return { status: 400, body: { error: 'Invalid equity query parameters' } }
    }
    params[key] = value
  }
  if (refreshing && (url.searchParams.size || !params.id ||
      (endpoint === 'instrument/refresh' ? !params.days : !params.periodEnd))) {
    return { status: 400, body: { error: 'Invalid equity refresh parameters' } }
  }
  if (endpoint === 'volatility') {
    const projected = await projectedVolatility(root, params)
    if (projected) return projected
  }
  if (endpoint === 'instruments' && !params.q && !params.kind && !params.coverage &&
      (params.page === undefined || params.page === '1')) return equityDirectory(root)
  if (endpoint !== 'market') {
    // Metadata and local chart ranges are read-only. Let an in-progress provider
    // refresh or settings change finish even if its browser request goes away.
    return runEquities(root, endpoint, payload, writes ? undefined : signal)
  }

  const commit = await equityCommit(root)
  if (marketCache?.root !== root || marketCache.equityCommit !== commit) {
    marketCache = { root, equityCommit: commit, expires: 0, snapshot: readSnapshot(root, commit) }
  }
  const current = marketCache
  const snapshot = await current.snapshot
  if (current.expires <= Date.now() && !current.refresh) {
    current.refresh = runEquities(root, endpoint, payload).then(async result => {
      if (result.status === 200) {
        current.snapshot = Promise.resolve(result)
        const file = cacheFile(root)
        const temp = `${file}.${process.pid}.tmp`
        try {
          await writeFile(temp, JSON.stringify({ ...(result.body as object), equity_commit: commit, valuation_version: valuationVersion }), { mode: 0o600 })
          await rename(temp, file)
        } catch {
          console.error('[equities.api] could not save overview snapshot')
        }
      }
      current.expires = Date.now() + (result.status === 200 ? 120_000 : 20_000)
      return result
    }).finally(() => { current.refresh = undefined })
  }
  const result = snapshot ?? await current.refresh ?? { status: 503, body: { error: 'Equity overview is refreshing' } }
  return withPublishedVolatility(root, result)
}

async function runEquities(root: string, endpoint: string, payload: Record<string, unknown>, signal?: AbortSignal): Promise<Response> {
  try {
    const volatility = endpoint === 'volatility' || payload.action === 'volatility'
    const env = volatility ? { ...process.env, SR_STORAGE_LOCK_TIMEOUT: '4' } : process.env
    const timeout = volatility ? 45_000 : endpoint === 'instrument/refresh' ? 60_000 : 120_000
    const { result } = startPython(root, ['-m', 'backend.markets.equities.api', root, endpoint, JSON.stringify(payload)],
      { env, timeout, maxBuffer: 12 * 1024 * 1024, signal })
    const { failure, stdout } = await result
    if (failure) throw failure
    return JSON.parse(stdout)
  } catch (error) {
    if (signal?.aborted) throw error
    const worker = error as { killed?: boolean }
    console.error('[equities.api]', worker.killed ? 'Worker timed out' : 'Worker failed')
    return worker.killed
      ? { status: 503, body: { error: 'Equity data is busy. Try again shortly.' } }
      : { status: 500, body: { error: 'Equity data could not be loaded' } }
  }
}
