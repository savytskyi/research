import { fetchJson, withTimeout } from './http.ts'

export async function riskRequest<T>(endpoint: string, params = new URLSearchParams(), signal?: AbortSignal): Promise<T> {
  return fetchJson<T>(
    `/api/risk-intel/${endpoint}?${params}`,
    {
      cache: 'no-store',
      signal: withTimeout(120_000, signal),
      failure: 'Risk intelligence unavailable'
    }
  )
}
