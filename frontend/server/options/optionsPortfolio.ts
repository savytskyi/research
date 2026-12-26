import { parsePythonResponse } from '../infra/pythonCli.ts'
import { OptionsApiError, runPython, type PythonRunner } from './optionsAnalytics.ts'

// /api/options/portfolio* -> `python -m backend.markets.options.portfolio_api <action> <params>` (options/portfolio_api.py).
// Never cached: positions change on every edit and live mode must not replay an old response.
//   GET    /api/options/portfolio?source=latest|live          positions + Greeks from stored data
//   POST   /api/options/portfolio/live                         refresh held contracts from live IBKR
//   POST   /api/options/portfolio/positions                    add  {instrument_type, future_con_id | option_con_id, quantity, broker?, note?}
//   PATCH  /api/options/portfolio/positions/<id>               edit {quantity?, broker?, note?}
//   DELETE /api/options/portfolio/positions/<id>
//   GET    /api/options/portfolio/futures?product=CL|MCL       contract selectors (stored IBKR contracts)
//   GET    /api/options/portfolio/expiries?future=<conId>
//   GET    /api/options/portfolio/strikes?expiry_id=<id>&right=C|P
// Mutations take ?source= too and return the recalculated portfolio.

export const PORTFOLIO_PREFIX = '/api/options/portfolio'
const QUERY = new Set(['source', 'product', 'future', 'expiry_id', 'right'])
const BODY = new Set(['instrument_type', 'future_con_id', 'option_con_id', 'quantity', 'broker', 'note'])

export function isPortfolioPath(pathname: string) {
  return pathname === PORTFOLIO_PREFIX || pathname.startsWith(`${PORTFOLIO_PREFIX}/`)
}

/** Resolves method + path to a Python action and its parameters; throws OptionsApiError for anything else. */
export function portfolioRequest(method: string, pathname: string, query: URLSearchParams, body: Record<string, unknown> = {}) {
  const params: Record<string, unknown> = {}
  for (const [key, value] of query) {
    if (!QUERY.has(key)) throw new OptionsApiError(`Unknown portfolio parameter: ${key}`, 400)
    params[key] = value
  }
  for (const [key, value] of Object.entries(body)) {
    if (!BODY.has(key)) throw new OptionsApiError(`Unknown portfolio field: ${key}`, 400)
    if (value != null && typeof value !== 'string' && typeof value !== 'number') throw new OptionsApiError(`Invalid portfolio field: ${key}`, 400)
    params[key] = value
  }
  const rest = pathname.slice(PORTFOLIO_PREFIX.length).replace(/^\//, '')
  const position = /^positions\/(\d{1,12})$/.exec(rest)
  let action: string | null = null
  if (method === 'GET' && rest === '') action = 'portfolio'
  else if (method === 'GET' && ['futures', 'expiries', 'strikes'].includes(rest)) action = rest
  else if (method === 'POST' && rest === 'live') action = 'live'
  else if (method === 'POST' && rest === 'positions') action = 'add'
  else if (position && (method === 'PATCH' || method === 'DELETE')) {
    action = method === 'PATCH' ? 'update' : 'delete'
    params.id = position[1]
  }
  if (!action) throw new OptionsApiError(`Portfolio route not found: ${method} ${pathname}`, 404)
  return { action, params }
}

export async function handlePortfolio(root: string, method: string, pathname: string, query: URLSearchParams,
  body: Record<string, unknown> = {}, run: PythonRunner = runPython, signal?: AbortSignal): Promise<unknown> {
  const { action, params } = portfolioRequest(method, pathname, query, body)
  const stdout = await run(['-m', 'backend.markets.options.portfolio_api', action, JSON.stringify(params)], root, undefined, method === 'GET' ? signal : undefined)
  return parsePythonResponse(stdout, OptionsApiError, 'Options portfolio returned invalid JSON')
}
