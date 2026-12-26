import { api } from '../lib/api'
import { createReadCache } from '../../shared/lib/readCache'
import type { MarketPulseResponse } from '../../shared/types/marketPulse'
import { useApi } from './useApi'

// Subject panels share the saved swing summary, falling back to a fresh calculation.
const panelPulse = createReadCache<MarketPulseResponse>({ ttlMs: 600_000, maxEntries: 1 })

function loadPanelPulse(signal: AbortSignal) {
  return panelPulse('swing', async shared => {
    const cached = await api.marketPulseCached('swing', shared, false).catch(() => {
      shared.throwIfAborted()
      return null
    })
    return cached?.pulse ?? api.marketPulse('swing', shared)
  }, signal)
}

export function usePanelPulse() {
  return useApi(loadPanelPulse, [])
}
