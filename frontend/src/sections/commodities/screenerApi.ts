import { createReadCache } from '../../../shared/lib/readCache.ts'
import { withTimeout } from '../../lib/http.ts'
import { getJson } from '../../charts/data/adapters.ts'
import type { Symbol, Volatility } from '../../../shared/commodities/screenerData.ts'

export function commodityRequest<T>(path: string, signal?: AbortSignal) {
  return getJson<T>(`${import.meta.env.BASE_URL}api/commodities/${path}`, withTimeout(110_000, signal))
}

type OptionIvResponse = { values: Partial<Record<Symbol, Volatility>> }
const optionIv = createReadCache<OptionIvResponse>({ ttlMs: 60_000, maxEntries: 1 })

export function loadOptionIv(signal?: AbortSignal) {
  return optionIv('option-iv', sharedSignal => commodityRequest('option-iv', sharedSignal), signal)
}
