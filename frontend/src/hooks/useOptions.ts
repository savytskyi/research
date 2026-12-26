import { cachedJson } from '../lib/http.ts'
import { useApi } from './useApi'
import { optionsUrl } from '../lib/optionsFlow'
import type { OptionsAnalyticsResponses, OptionsUnavailable } from '../../shared/types/optionsAnalytics'

const get = cachedJson({
  ttlMs: 5 * 60_000,
  maxEntries: 300,
  failure: status => `Options request failed: ${status}`
})

export type OptionsParams = Record<string, string | number | null | undefined>
export type OptionsResult<E extends keyof OptionsAnalyticsResponses> = OptionsAnalyticsResponses[E] | OptionsUnavailable

export function fetchOptions<E extends keyof OptionsAnalyticsResponses>(endpoint: E, params: OptionsParams, signal?: AbortSignal): Promise<OptionsResult<E>> {
  return get<OptionsResult<E>>(optionsUrl(endpoint, params), signal)
}

/** Loads the selected endpoint and filters, or waits until the selection is complete. */
export function useOptions<E extends keyof OptionsAnalyticsResponses>(endpoint: E, params: OptionsParams | null) {
  const url = params ? optionsUrl(endpoint, params) : null
  return useApi(signal => params ? fetchOptions(endpoint, params, signal) : Promise.resolve(null), [url])
}

export function isUnavailable(value: unknown): value is OptionsUnavailable {
  return typeof value === 'object' && value != null && (value as { status?: string }).status === 'unavailable'
}
