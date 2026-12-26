import type { MarketPulseResponse } from '../../shared/types/marketPulse'

/**
 * The fresh summary, with every top-level part whose content equals the cached summary's replaced by the cached object,
 * so memoized sections see the same reference and do not render again. Content is compared exactly (JSON), so a part
 * that changed in any way is always the fresh one; generatedAt and everything else that differs stay fresh.
 */
export function shareUnchanged(cached: MarketPulseResponse, fresh: MarketPulseResponse): MarketPulseResponse {
  const out: Record<string, unknown> = { ...fresh }
  const old = cached as unknown as Record<string, unknown>
  for (const key of Object.keys(out)) {
    if (key in old && old[key] !== null && typeof old[key] === 'object' && JSON.stringify(old[key]) === JSON.stringify(out[key])) out[key] = old[key]
  }
  return out as MarketPulseResponse
}
