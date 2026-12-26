import { HttpRequestError, validateQueryParams } from '../infra/httpRequest.ts'
import { parsePythonResponse, pythonCli, type PythonRunner } from '../infra/pythonCli.ts'

// /api/risk-intel/<endpoint> -> `python -m backend.analytics.risk_intel.api <endpoint> <params>`.
// Every statistic stays in Python; this layer validates parameters without caching portfolio responses.
export const RISK_INTEL_ENDPOINTS = ['overview', 'scenario', 'signals', 'definitions'] as const
const PARAMETERS = new Set(['source', 'price', 'vol', 'days'])

export class RiskIntelApiError extends HttpRequestError {}

export const runRiskIntelPython = pythonCli('Risk intelligence', { maxBuffer: 32 * 1024 * 1024, timeout: 120_000 })

export function riskIntelParameters(query: URLSearchParams) {
  return validateQueryParams(query, {
    allowed: PARAMETERS,
    label: 'risk-intel',
    ErrorType: RiskIntelApiError,
    validate: (key, value) => (key === 'source'
      ? ['latest', 'live'].includes(value)
      : value.trim() !== '' && Number.isFinite(Number(value))),
  })
}

// No response cache: positions, cached quotes and freshness may change independently.
export async function loadRiskIntel(root: string, endpoint: string, query: URLSearchParams,
  run: PythonRunner = runRiskIntelPython, signal?: AbortSignal): Promise<unknown> {
  if (!(RISK_INTEL_ENDPOINTS as readonly string[]).includes(endpoint)) throw new RiskIntelApiError(`Risk endpoint not found: ${endpoint}`, 404)
  const params = riskIntelParameters(query)
  const stdout = await run(['-m', 'backend.analytics.risk_intel.api', endpoint, JSON.stringify(params)], root, undefined, signal)
  return parsePythonResponse(stdout, RiskIntelApiError, 'Risk intelligence returned invalid JSON')
}
