import { parsePythonResponse, pythonCli, type PythonRunner } from '../infra/pythonCli.ts'
import { HttpRequestError } from '../infra/httpRequest.ts'
import { isPrivateAddress } from '../infra/env.ts'

export class EventsApiError extends HttpRequestError {}

const runEventsPython = pythonCli('Events API', { maxBuffer: 64 * 1024 * 1024, timeout: 60_000 })

// /api/events/* -> `python -m backend.analytics.events.api <action> <params>` (events/api.py). SQLite is the system of
// record; nothing is computed here. Never cached: consensus entries change the response immediately.
//   GET  /api/events/types
//   GET  /api/events/upcoming?type=&limit=
//   GET  /api/events/historical?type=&limit=&before=&metric=
//   GET  /api/events/detail?id=eia_wpsr:2026-10-09
//   POST /api/events/expectations  {id, values: {metric: "-1.8m" | number | null}, source?, note?}
//   GET  /api/events/study-options?type=      Event Studies choices and coverage
//   GET  /api/events/study?type=&instrument=&horizon=&measure=&metric=&surprise=&surprise_min=&surprise_max=
//        &z_bucket=&conditions=&date_from=&date_to=&curve=&inventory=&min_days_to_expiry=&timing=&win=&limit=
//   GET  /api/events/reactions?id=            every instrument's reaction for one event
//   GET  /api/events/calendar?days=&type=&importance=   Events & Catalysts calendar
//   GET  /api/events/catalyst?id=cftc_cot:2026-10-27     one catalyst: tracking, distribution, post-release, reactions
//   GET  /api/events/releases?days=           recent releases with deviation flags (also feeds Market Pulse)
//   GET  /api/events/api-weekly?limit=        hand-entered API inventory changes, cross-checks, API vs EIA
//   POST /api/events/api-weekly/observations  {week_ending, values: {metric: "-1.2m"}, source, kind?, source_kind?,
//        source_url?, released_at?, retrieved_at?, units?, note?}   one entry; all values saved or none
//   POST /api/events/api-weekly/news-review  {article_id, decision: approve|dismiss, reason?}   one news candidate
// API weekly figures are available through the private dashboard and its reverse proxy.
// Expectations are accepted only before the scheduled release; the Python layer enforces it (409 afterwards).

export const EVENTS_PREFIX = '/api/events'
const ROUTES: Record<string, { method: string; action: string; query: string[] }> = {
  types: { method: 'GET', action: 'types', query: [] },
  upcoming: { method: 'GET', action: 'upcoming', query: ['type', 'limit'] },
  historical: { method: 'GET', action: 'historical', query: ['type', 'limit', 'before', 'metric'] },
  detail: { method: 'GET', action: 'event', query: ['id'] },
  expectations: { method: 'POST', action: 'expect', query: [] },
  'study-options': { method: 'GET', action: 'study_options', query: ['type'] },
  study: {
    method: 'GET', action: 'study',
    query: ['type', 'instrument', 'horizon', 'measure', 'metric', 'surprise', 'surprise_min', 'surprise_max', 'z_bucket',
      'conditions', 'date_from', 'date_to', 'curve', 'inventory', 'min_days_to_expiry', 'timing', 'win', 'limit']
  },
  reactions: { method: 'GET', action: 'reactions', query: ['id'] },
  calendar: { method: 'GET', action: 'calendar', query: ['days', 'type', 'importance'] },
  catalyst: { method: 'GET', action: 'catalyst', query: ['id'] },
  releases: { method: 'GET', action: 'releases', query: ['days'] },
  'api-weekly': { method: 'GET', action: 'api_weekly', query: ['limit'] },
  'api-weekly/observations': { method: 'POST', action: 'api_observe', query: [] },
  'api-weekly/news-review': { method: 'POST', action: 'api_news_review', query: [] }
}
const RESTRICTED_ACTIONS = new Set(['api_weekly', 'api_observe', 'api_news_review'])
const MAX_PARAM = 300
const BODY = new Set(['id', 'values', 'source', 'note'])
const MAX_VALUES = 30

export function isEventsPath(pathname: string) {
  return pathname === EVENTS_PREFIX || pathname.startsWith(`${EVENTS_PREFIX}/`)
}

function expectationBody(body: Record<string, unknown>) {
  for (const key of Object.keys(body)) if (!BODY.has(key)) throw new EventsApiError(`Unknown expectation field: ${key}`, 400)
  if (typeof body.id !== 'string' || !body.id) throw new EventsApiError('id is required', 400)
  for (const key of ['source', 'note'] as const) {
    if (body[key] != null && typeof body[key] !== 'string') throw new EventsApiError(`${key} must be text`, 400)
  }
  const values = body.values
  if (typeof values !== 'object' || values == null || Array.isArray(values)) throw new EventsApiError('values must be an object {metric: value}', 400)
  const entries = Object.entries(values)
  if (!entries.length || entries.length > MAX_VALUES) throw new EventsApiError(`values must hold 1-${MAX_VALUES} metrics`, 400)
  for (const [metric, value] of entries) {
    if (!/^[a-z][a-z0-9_]{0,40}$/.test(metric)) throw new EventsApiError(`Invalid metric name: ${metric}`, 400)
    if (value != null && typeof value !== 'string' && typeof value !== 'number') throw new EventsApiError(`Invalid value for ${metric}`, 400)
  }
  // Backfilling a never-entered consensus after the release is a deliberate CLI action (python -m backend.analytics.events.cli).
  return { id: body.id, values, source: body.source ?? null, note: body.note ?? null }
}

const API_TEXT = ['week_ending', 'kind', 'units', 'source', 'source_kind', 'source_url', 'released_at', 'retrieved_at', 'note'] as const
const API_FIELDS = new Set<string>([...API_TEXT, 'values'])
const API_METRICS = new Set(['crude', 'gasoline', 'distillate', 'distillates', 'cushing',
  'crude_inventories', 'gasoline_inventories', 'distillate_inventories', 'cushing_inventories'])

/** Shape checks only; parsing, units, signs and the release-time rules live in api_weekly/service.py. */
export function apiObservationBody(body: Record<string, unknown>) {
  for (const key of Object.keys(body)) if (!API_FIELDS.has(key)) throw new EventsApiError(`Unknown API entry field: ${key}`, 400)
  const out: Record<string, unknown> = {}
  for (const key of API_TEXT) {
    const value = body[key]
    if (value == null || value === '') continue
    if (typeof value !== 'string' || value.length > MAX_PARAM) throw new EventsApiError(`${key} must be text up to ${MAX_PARAM} characters`, 400)
    out[key] = value
  }
  if (!out.week_ending) throw new EventsApiError('week_ending is required', 400)
  if (!out.source) throw new EventsApiError('source is required', 400)
  const values = body.values
  if (typeof values !== 'object' || values == null || Array.isArray(values)) throw new EventsApiError('values must be an object {metric: value}', 400)
  const entries = Object.entries(values)
  if (!entries.length || entries.length > API_METRICS.size) throw new EventsApiError('values must hold 1-4 metrics', 400)
  for (const [metric, value] of entries) {
    if (!API_METRICS.has(metric)) throw new EventsApiError(`Unknown API metric: ${metric}`, 400)
    if (value != null && typeof value !== 'string') throw new EventsApiError(`Value for ${metric} must be text such as -1.2m`, 400)
  }
  out.values = values
  return out
}

/** Review decisions on news candidates; the Python layer re-checks everything. */
export function newsReviewBody(body: Record<string, unknown>) {
  for (const key of Object.keys(body)) if (!['article_id', 'decision', 'reason'].includes(key)) throw new EventsApiError(`Unknown review field: ${key}`, 400)
  if (typeof body.article_id !== 'string' || !/^[0-9a-f]{8,64}$/.test(body.article_id)) throw new EventsApiError('article_id must be a Hermes article id', 400)
  if (body.decision !== 'approve' && body.decision !== 'dismiss') throw new EventsApiError('decision must be approve or dismiss', 400)
  if (body.reason != null && (typeof body.reason !== 'string' || body.reason.length > MAX_PARAM)) throw new EventsApiError(`reason must be text up to ${MAX_PARAM} characters`, 400)
  return { article_id: body.article_id, decision: body.decision, ...(body.reason ? { reason: body.reason } : {}) }
}

/** Restrict API weekly requests to private-network or loopback peers, including the dashboard proxy. */
export function assertEventsAccess(pathname: string, remoteAddress: string | undefined) {
  const route = ROUTES[pathname.slice(EVENTS_PREFIX.length).replace(/^\//, '')]
  if (!route || !RESTRICTED_ACTIONS.has(route.action)) return
  if (!isPrivateAddress(remoteAddress)) {
    throw new EventsApiError('API inventory figures are licence-restricted and only available on the local network', 403)
  }
}

/** Resolves method + path to a Python action and its parameters; throws OptionsApiError for anything else. */
export function eventsRequest(method: string, pathname: string, query: URLSearchParams, body: Record<string, unknown> = {}) {
  const route = ROUTES[pathname.slice(EVENTS_PREFIX.length).replace(/^\//, '')]
  if (!route || route.method !== method) throw new EventsApiError(`Events route not found: ${method} ${pathname}`, 404)
  const params: Record<string, unknown> = {}
  for (const [key, value] of query) {
    if (!route.query.includes(key)) throw new EventsApiError(`Unknown events parameter: ${key}`, 400)
    if (value.length > MAX_PARAM) throw new EventsApiError(`Parameter too long: ${key}`, 400)
    if (value === '') continue
    params[key] = value
  }
  if (route.action === 'expect') return { action: route.action, params: expectationBody(body) }
  if (route.action === 'api_observe') return { action: route.action, params: apiObservationBody(body) }
  if (route.action === 'api_news_review') return { action: route.action, params: newsReviewBody(body) }
  return { action: route.action, params }
}

export async function handleEvents(root: string, method: string, pathname: string, query: URLSearchParams,
  body: Record<string, unknown> = {}, run: PythonRunner = runEventsPython, signal?: AbortSignal): Promise<unknown> {
  const { action, params } = eventsRequest(method, pathname, query, body)
  const stdout = await run(['-m', 'backend.analytics.events.api', action, JSON.stringify(params)], root, undefined, method === 'GET' || method === 'HEAD' ? signal : undefined)
  return parsePythonResponse(stdout, EventsApiError, 'Events API returned invalid JSON')
}
