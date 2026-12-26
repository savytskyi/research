import { createReadCache } from '../../shared/lib/readCache.ts'
import { parsePythonResponse, pythonCli } from '../infra/pythonCli.ts'
import { HttpRequestError } from '../infra/httpRequest.ts'
import { resolve } from 'node:path'
import { fileStamp } from '../infra/fileStamp.ts'
import { datasetDirectoryInputs } from '../storage/datasets.ts'
import { databaseInputs } from '../storage/storagePaths.ts'
import { loadGulfShipping } from '../trade/gulfShipping.ts'
import type { GulfShippingResponse } from '../../shared/lib/gulfShipping.ts'

// /api/market-intelligence/<endpoint> → `python -m backend.analytics.market_intelligence.api <endpoint> <params>`
// All computation stays in Python; this layer validates parameters and caches until the DB changes.

export const MARKET_INTEL_ENDPOINTS = ['status', 'drivers', 'driver', 'review', 'scenarios', 'expectations', 'scenario_chart', 'polymarket',
  'polymarket_market', 'observations'] as const
export type MarketIntelEndpoint = typeof MARKET_INTEL_ENDPOINTS[number]
// Mutations: POST only, never cached. Approving/rejecting a suggested market -> driver mapping (which also links
// approved markets to driver catalysts); dismissing/reopening a Hermes review-queue group; saving a horizon's manual
// scenario table; setting a driver's manual expectation. Physical observation manual entry and approval.
export const MARKET_INTEL_WRITE_ENDPOINTS = ['polymarket_mapping', 'review_decision', 'scenario_save', 'driver_expectation',
  'observation_save', 'observation_approve'] as const

const PARAMETERS = new Set(['category', 'direction', 'id', 'limit', 'all', 'quality', 'horizon', 'market', 'days', 'view', 'indicator', 'status'])
const WRITE_PARAMETERS: Record<string, Set<string>> = {
  polymarket_mapping: new Set(['id', 'decision', 'note']),
  review_decision: new Set(['kind', 'key', 'decision']),
  scenario_save: new Set(['horizon', 'note', 'items']),
  driver_expectation: new Set(['driver_id', 'probability_pct', 'horizon_date', 'assumption', 'source']),
  observation_save: new Set(['id', 'indicator_id', 'indicator_name', 'benchmark', 'region', 'source_name',
    'source_author', 'source_url', 'publication_date', 'report_period', 'observation_date',
    'market_structure', 'structure_change', 'evidence_excerpt', 'classification',
    'has_numeric_values', 'futures_structure', 'agrees_with_futures', 'status']),
  observation_approve: new Set(['id']),
}
// scenario_save rows: the only structured (array) parameter. Python validates values and the 100% sum.
const SCENARIO_ITEM_KEYS = new Set(['id', 'slug', 'title', 'description', 'direction', 'exclusive', 'active', 'probability_pct',
  'wti_low', 'wti_high', 'note'])
const MAX_SCENARIO_ITEMS = 12
// Views that also read (read-only) the options DB, so its stamp joins their cache key.
const PRICE_ENDPOINTS = new Set(['drivers', 'driver', 'scenarios', 'expectations', 'scenario_chart'])
// Scenario views also read existing clean outputs (PortWatch, EIA weekly, STEO); their stamps join the cache key. The EIA
// weekly datasets are stored in the fundamentals database, so its commit marker stands for them.
const CONTEXT_FILES = ['portwatch_global/current.json', 'steo']
const CONTEXT_ENDPOINTS = new Set(['scenarios', 'expectations', 'drivers'])
const MAX_CACHED = 50

export class MarketIntelApiError extends HttpRequestError {}

const runPython = pythonCli('Market intelligence', { maxBuffer: 8 * 1024 * 1024, timeout: 30_000 })

function parseEnvelope(stdout: string) {
  return parsePythonResponse(stdout, MarketIntelApiError, 'Market intelligence returned invalid JSON')
}

function scenarioItems(value: unknown) {
  if (!Array.isArray(value) || value.length === 0 || value.length > MAX_SCENARIO_ITEMS) {
    throw new MarketIntelApiError(`items must be a list of 1-${MAX_SCENARIO_ITEMS} scenarios`, 400)
  }
  return value.map((item, i) => {
    if (!item || typeof item !== 'object' || Array.isArray(item)) throw new MarketIntelApiError(`Scenario ${i + 1} must be an object`, 400)
    const row: Record<string, string | number | boolean | null> = {}
    for (const [key, v] of Object.entries(item as Record<string, unknown>)) {
      if (!SCENARIO_ITEM_KEYS.has(key)) throw new MarketIntelApiError(`Unknown scenario field: ${key}`, 400)
      if (v !== null && !['string', 'number', 'boolean'].includes(typeof v)) throw new MarketIntelApiError(`Invalid value for ${key}`, 400)
      if (typeof v === 'string' && v.length > 500) throw new MarketIntelApiError(`Scenario field too long: ${key}`, 400)
      row[key] = v as string | number | boolean | null
    }
    return row
  })
}

export async function postMarketIntel(root: string, endpoint: string, body: unknown): Promise<unknown> {
  const allowed = WRITE_PARAMETERS[endpoint]
  if (!allowed) throw new MarketIntelApiError(`Market intelligence endpoint does not accept POST: ${endpoint}`, 405)
  if (!body || typeof body !== 'object' || Array.isArray(body)) throw new MarketIntelApiError('Body must be a JSON object', 400)
  const params: Record<string, unknown> = {}
  for (const [key, value] of Object.entries(body as Record<string, unknown>)) {
    if (!allowed.has(key)) throw new MarketIntelApiError(`Unknown market intelligence parameter: ${key}`, 400)
    if (endpoint === 'scenario_save' && key === 'items') {
      params[key] = scenarioItems(value)
      continue
    }
    if (value === null && endpoint === 'driver_expectation') {
      params[key] = null
      continue
    }
    // observation_save allows booleans and null for optional fields
    if (endpoint === 'observation_save' && (typeof value === 'boolean' || value === null)) {
      params[key] = value
      continue
    }
    if (typeof value !== 'string' && typeof value !== 'number') throw new MarketIntelApiError(`Invalid value for ${key}`, 400)
    if (String(value).length > 500) throw new MarketIntelApiError(`Market intelligence parameter too long: ${key}`, 400)
    params[key] = value
  }
  const result = parseEnvelope(await runPython(['-m', 'backend.analytics.market_intelligence.api', endpoint, JSON.stringify(params)], root))
  cache.clear()
  return result
}

/**
 * What the Drivers table reuses from the Hormuz & Gulf Oil Flows page: its Saudi cross-check (JODI / partner-reported
 * exports as % of pre-disruption normal, per month) and its data-quality flags, exactly as that page computes them.
 * Nothing is recalculated here; on failure the drivers view says Gulf Flows is unavailable.
 */
export function gulfForDrivers(value: GulfShippingResponse | null, error?: string) {
  if (!value || value.error) return { error: error || value?.error || 'Unavailable' }
  const check = value.crossCheck
  return {
    crossCheck: check && {
      status: check.status, basisMonth: check.basisMonth, detail: check.detail,
      months: check.months.map(m => ({ month: m.month, jodiPct: m.jodiPct, partnerPct: m.partnerPct, pwPct: m.pwPct })),
    },
    flags: value.flags.map(f => ({ entityId: f.entityId, kind: f.kind, since: f.since, inherited: f.inherited, detail: f.detail })),
  }
}

async function gulfParam(root: string) {
  try {
    return gulfForDrivers(await loadGulfShipping(root, 'summary'))
  } catch (error) {
    return gulfForDrivers(null, error instanceof Error ? error.message : 'Unavailable')
  }
}
const cache = createReadCache<unknown>({ maxEntries: MAX_CACHED })

export async function loadMarketIntel(root: string, endpoint: string, query: URLSearchParams, signal?: AbortSignal): Promise<unknown> {
  if (!(MARKET_INTEL_ENDPOINTS as readonly string[]).includes(endpoint)) {
    throw new MarketIntelApiError(`Market intelligence endpoint not found: ${endpoint}`, 404)
  }
  const params: Record<string, string> = {}
  for (const [key, value] of query) {
    if (!PARAMETERS.has(key)) throw new MarketIntelApiError(`Unknown market intelligence parameter: ${key}`, 400)
    if (key in params) throw new MarketIntelApiError(`Repeated market intelligence parameter: ${key}`, 400)
    if (value.length > 200) throw new MarketIntelApiError(`Market intelligence parameter too long: ${key}`, 400)
    params[key] = value
  }
  // research.duckdb holds drivers/scenarios, polymarket.duckdb the market states, ibkr.duckdb the futures prices.
  const files = await databaseInputs(root, 'research', 'polymarket')
  if (PRICE_ENDPOINTS.has(endpoint)) files.push(...await databaseInputs(root, 'ibkr'))
  if (CONTEXT_ENDPOINTS.has(endpoint)) {
    const clean = process.env.MI_CLEAN_DIR || resolve(root, 'data/clean')
    files.push(...CONTEXT_FILES.map(f => resolve(clean, f)), ...await datasetDirectoryInputs(root, resolve(clean, 'eia') + '/'))
  }
  const stamp = (await Promise.all(files.map(fileStamp))).join('|')
  signal?.throwIfAborted()
  // Added after validation, so it can never come from the query string.
  const extra = endpoint === 'drivers' ? { gulf: await gulfParam(root) } : {}
  const key = `${root}\n${stamp}\n${endpoint}\n${JSON.stringify(Object.entries(params).sort())}\n${JSON.stringify(extra)}`
  return cache(key, sharedSignal => runPython([
    '-m', 'backend.analytics.market_intelligence.api', endpoint, JSON.stringify({ ...params, ...extra })
  ], root, undefined, sharedSignal).then(parseEnvelope), signal)
}
