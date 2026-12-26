import { createHash } from 'node:crypto'
import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { contractFreshness } from '../../shared/lib/intelligence.ts'
import { HttpRequestError } from '../infra/httpRequest.ts'
import { NotPublishedError } from '../infra/notPublished.ts'

type Entry = { id: string; file: string; sha256: string; status?: string; latestDate?: string }
type Index = { series: Entry[]; curves: Record<string, Entry>; freshnessAsOf?: string; health?: unknown; failures?: unknown[] }

function withFreshness<T extends { status?: string; latestDate?: string }>(entry: T, today: string): T {
  if (entry.status === 'current' && entry.latestDate && Date.parse(today) - Date.parse(entry.latestDate) > 10 * 86400000) return { ...entry, status: 'stale' }
  return entry
}

export async function loadPricing(root: string, series: string | null = null, curve: string | null = null) {
  const directory = resolve(root, 'data/derived/pricing')
  let index: Index
  try {
    index = JSON.parse(await readFile(resolve(directory, 'index.json'), 'utf8')) as Index
  } catch {
    throw new NotPublishedError('Pricing data unavailable. Run python -m backend.markets.pricing.sync.')
  }
  const today = new Date().toISOString().slice(0, 10)
  if (!series && !curve) {
    index.series = index.series.map(entry => withFreshness(entry, today))
    index.freshnessAsOf = today
    try {
      const health = JSON.parse(await readFile(resolve(root, 'state/pricing_health.json'), 'utf8'))
      index.health = health
      if (['partial', 'failed'].includes(health.status) && Array.isArray(health.failures)) index.failures = health.failures
    }
    catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') index.health = {
        status: 'failed',
        error: 'Pricing health report could not be read'
      } }
    return index
  }
  const entry = curve ? Object.hasOwn(index.curves, curve) ? index.curves[curve] : undefined : index.series.find(item => item.id === series)
  if (!entry || !/^[a-z0-9_]+-[a-f0-9]{64}\.json$/.test(entry.file)) throw new HttpRequestError('Pricing dataset not found', 404)
  const bytes = await readFile(resolve(directory, entry.file))
  const digest = createHash('sha256').update(bytes).digest('hex')
  if (digest !== entry.sha256 || !entry.file.endsWith(`-${digest}.json`)) throw new Error('Pricing checksum mismatch')
  const payload = JSON.parse(bytes.toString('utf8'))
  // Each diesel-crack variant has its own latest observation; re-judge them per request like the series above.
  if (curve === 'diesel_crack' && Array.isArray(payload.variants)) payload.variants = payload.variants.map((variant: Entry) => withFreshness(variant, today))
  if (curve === 'contracts') {
    const latest = payload.latest
    // Re-judged per request: the prepared status is as of preparation. Collector cadence and the CME closure window
    // come from pricing/contracts.py (liveStaleAfterSeconds, marketClosed).
    if (latest) payload.status = contractFreshness(latest, payload.liveStaleAfterSeconds ?? 300, payload.marketClosed, Date.now(), payload.settlementStaleAt)
    payload.freshnessAsOf = new Date().toISOString()
    try {
      payload.health = JSON.parse(await readFile(resolve(root, 'state/contract_prices_health.json'), 'utf8'))
    }
    catch (error) { if ((error as NodeJS.ErrnoException).code !== 'ENOENT') payload.health = {
        status: 'failed',
        error: 'Contract source health could not be read'
      } }
  }
  return withFreshness(payload, today) as unknown
}
