import type { ChinaProductsResponse } from '../types/data'

export function inventorySnapshotMatches(metrics: Record<string, unknown> | null, digest: string) {
  return metrics != null && typeof metrics._data_sha256 === 'string' && metrics._data_sha256 === digest
}

export function inventoryContext(data: ChinaProductsResponse, today = new Date()) {
  const latest = data.points.at(-1)
  if (!latest || !data.metrics) return 'Insufficient verified data for product-market interpretation.'
  if (data.status === 'cached') return 'Current product-market interpretation is unavailable because this run used cached source responses without a new upstream fetch.'
  const age = (today.getTime() - Date.parse(`${latest.date}T00:00:00Z`)) / 86_400_000
  // 'partial' = only historical articles failed; the recent window is complete.
  if ((data.status !== 'ok' && data.status !== 'partial') || !Number.isFinite(age) || Math.floor(age) > 14) {
    return 'Current product-market interpretation is unavailable because the latest sync is incomplete or the observations are stale.'
  }
  return `As of ${latest.date}: ${data.metrics.interpretation}`
}
