/**
 * Dataset search for the chart builder (/api/charts/datasets?q=…&limit=…).
 *
 * The chart picker queries only matching descriptors from the published Energy catalog. It returns a short list in the
 * shared chart namespace: `energy:<series id>`, `futures:<product>:<interval>`, `curve:<product>` and
 * `curve:eia-rank:<product>`. Read-only.
 */
import { energyDb } from '../energy/energyDb.ts'
import { HttpRequestError } from '../infra/httpRequest.ts'
import { PRODUCTS, futuresUnit } from './chartBars.ts'
import { ARCHIVAL_PRODUCTS } from './chartArchival.ts'
import type { EnergySeries } from '../../shared/types/energy.ts'

export type ChartDatasetDescriptor = {
  id: string; title: string; kind: 'series' | 'ohlcv' | 'curve'; source: string; unit: string; frequency: string; tags: string[]
}

function futuresDescriptors(): ChartDatasetDescriptor[] {
  return Object.entries(PRODUCTS).flatMap(([product, name]) => ([
    {
      id: `futures:${product}:1d`,
      title: `${name} · front month · daily bars`,
      kind: 'ohlcv' as const,
      source: 'IBKR',
      unit: futuresUnit(product),
      frequency: 'daily',
      tags: [
        'futures',
        'price',
        product.toLowerCase()
      ]
    },
    {
      id: `curve:${product}`,
      title: `${name} · futures curve by delivery month`,
      kind: 'curve' as const,
      source: 'IBKR',
      unit: futuresUnit(product),
      frequency: 'daily',
      tags: [
        'futures',
        'curve',
        'term structure',
        product.toLowerCase()
      ]
    },
    ...([
      'CL',
      'BZ',
      'NG',
      'HG',
      'GC',
      'SI',
      'ZC',
      'ZW',
      'ZS'
    ].includes(product) ? [{
      id: `futures:${product}:15m`,
      title: `${name} · front month · 15-min bars`,
      kind: 'ohlcv' as const,
      source: 'IBKR',
      unit: futuresUnit(product),
      frequency: 'intraday',
      tags: [
        'futures',
        'price',
        'intraday',
        product.toLowerCase()
      ]
    }] : []),
  ]))
}

/** EIA archival rank curves (M1–M4, historical; server/chartArchival.ts). */
function archivalDescriptors(): ChartDatasetDescriptor[] {
  return Object.entries(ARCHIVAL_PRODUCTS).map(([product, p]) => ({
    id: `curve:eia-rank:${product}`, title: `${p.name} · futures curve by contract rank (M1–M4, historical)`, kind: 'curve' as const, source: 'EIA',
    unit: p.unit, frequency: 'daily', tags: ['futures', 'curve', 'rank', 'archival', 'eia', product],
  }))
}

type ChartCatalogSeries = Pick<EnergySeries,
  'id' | 'title' | 'source' | 'unit' | 'frequency' | 'source_series_id' | 'country' | 'region' | 'metric' | 'product' | 'commodity' | 'scope'>

function energyDescriptor(s: ChartCatalogSeries): ChartDatasetDescriptor {
  return {
    id: `energy:${s.id}`, title: s.title, kind: 'series', source: s.source, unit: s.unit, frequency: s.frequency,
    tags: [s.source_series_id, s.country, s.region, s.metric, s.product, s.commodity, s.scope].filter((v): v is string => Boolean(v)),
  }
}

/** Score: every query word must appear; title hits, EIA, preferred and numeric series rank first. */
export function rankSeries(series: EnergySeries[], query: string, limit: number): EnergySeries[] {
  const words = query.toLowerCase().split(/\s+/).filter(Boolean)
  if (!words.length) return []
  const scored: Array<[number, EnergySeries]> = []
  for (const s of series) {
    const title = s.title.toLowerCase()
    const hay = `${title} ${s.source_series_id} ${s.id} ${s.source} ${s.country ?? ''} ${s.region ?? ''} ${s.metric} ${s.product} ${s.commodity}`.toLowerCase()
    if (!words.every(w => hay.includes(w))) continue
    let score = words.filter(w => title.includes(w)).length * 4
    if (s.source === 'EIA') score += 3
    if (s.preferred) score += 2
    if ((s.numeric_observations ?? s.observations ?? 0) > 0) score += 1
    scored.push([score, s])
  }
  scored.sort((a, b) => b[0] - a[0] || a[1].title.localeCompare(b[1].title))
  return scored.slice(0, limit).map(([, s]) => s)
}

export async function searchChartDatasets(root: string, query: string, limit = 40, signal?: AbortSignal): Promise<{ datasets: ChartDatasetDescriptor[] }> {
  const q = query.trim().toLowerCase()
  const cap = Math.min(Math.max(1, Math.floor(limit) || 40), 100)
  const futures = [
    ...futuresDescriptors(),
    ...archivalDescriptors()
  ].filter(d => !q || q.split(/\s+/).every(w => `${d.id} ${d.title} ${d.tags.join(' ')}`.toLowerCase().includes(w)))
  if (!q) return { datasets: futures.slice(0, cap) }
  if (futures.length >= cap) return { datasets: futures.slice(0, cap) }
  const terms = q.split(/\s+/)
  if (terms.length > 32 || terms.some(term => term.length > 200)) {
    throw new HttpRequestError('Chart catalog search is too long', 400)
  }
  const series = await energyDb(root).request<ChartCatalogSeries[]>('chart_search', { terms, limit: cap - futures.length }, signal)
  return { datasets: [...futures, ...series.map(energyDescriptor)] }
}
