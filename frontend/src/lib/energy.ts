import { monthsBefore, RANGE_MONTHS } from '@savytskyi/charts/core/ranges'
export { availableRanges, monthsBefore, RANGE_MONTHS } from '@savytskyi/charts/core/ranges'
import { cachedJson } from './http.ts'
import type { DetailedTradeIndex, DetailedTradeHistory } from '../../shared/types/petroleumTrade'
import type { EnergyFrequency, EnergyPoint, EnergyCatalog, EnergyHistory, EnergySeries, SourceHealth } from '../../shared/types/energy.ts'
import type { QualityOverview } from '../../shared/lib/dataQuality.ts'

const get = cachedJson({ ttlMs: 60_000, maxEntries: 256, failure: 'Energy data unavailable' })

export const energyApi = {
  detailedTrade: (signal?: AbortSignal) => get<DetailedTradeIndex>('/api/energy/petroleum-trade', signal),
  detailedTradeHistory: (id: string, signal?: AbortSignal) => get<DetailedTradeHistory>(`/api/energy/petroleum-trade?id=${encodeURIComponent(id)}`, signal),
  health: (signal?: AbortSignal) => get<Record<string, SourceHealth>>('/api/energy/health', signal),
  quality: (signal?: AbortSignal) => get<QualityOverview>('/api/energy/quality', signal),
  comparison: (id:string, signal?: AbortSignal) => get<EnergySeries[]>(`/api/energy/comparison/${encodeURIComponent(id)}`, signal),
  tradeCountry: (country: string, period?: string, signal?: AbortSignal) => get<EnergySeries[]>(`/api/energy/trade/${encodeURIComponent(country)}${period ? `?period=${encodeURIComponent(period)}` : ''}`, signal),
  catalog: (country?: string, view?: string, signal?: AbortSignal) => get<EnergyCatalog>(`/api/energy/catalog${country || view ? `?${[
    country ? `country=${encodeURIComponent(country)}` : '',
    view ? `view=${encodeURIComponent(view)}` : ''
  ].filter(Boolean).join('&')}` : ''}`, signal),
  overview: (group?: string, period?: string, signal?: AbortSignal) => get<EnergyOverview>(`/api/energy/overview${group ? `?group=${encodeURIComponent(group)}&period=${encodeURIComponent(period || '')}` : ''}`, signal),
  history: (id: string, signal?: AbortSignal) => get<EnergyHistory>(`/api/energy/series/${encodeURIComponent(id)}`, signal),
  chart: (id: string, signal?: AbortSignal) => get<EnergyHistory>(`/api/energy/series/${encodeURIComponent(id)}?compact=1`, signal)
}
export type EnergyOverview = {
  groups: Array<{
    key: string;
    metric: string;
    source: string;
    product: string;
    frequency: string;
    unit: string;
    scope: string;
    count: number;
    periods: string[]
  }>
  countries?: Array<{ iso2: string; display_name: string }>
  sync_runs?: Array<{ source: string; dataset: string; status: string; detail?: string | null }>
  published_at?: string | null
  period?: string
  rows?: Array<{
    meta: {
      id: string;
      title: string;
      country: string | null;
      region: string | null;
      source: string;
      metric: string;
      product: string;
      unit: string;
      frequency: string;
      scope: string
    };
    value: number;
    growth: number | null;
    percentile: number | null;
    revision_id: number
  }>
}
export const energySections = [
  'Overview',
  'Countries',
  'Oil',
  'Production',
  'Supply',
  'Demand',
  'Products',
  'Trade',
  'Refining',
  'Inventories',
  'Shipping',
  'Aviation',
  'Drilling',
  'Gas & LNG',
  'Weather',
  'Gulf Supply Disruptions',
  'Macro',
  'Long-term',
  'Prices',
  'Positioning',
  'Data Sources'
]
export const countrySections = [
  'Overview',
  'Oil Balance',
  'Production',
  'Consumption',
  'Products',
  'Refining',
  'Trade',
  'Inventories',
  'Drilling',
  'Shipping',
  'Aviation',
  'Gas & LNG',
  'Macro',
  'Long-term',
  'Weather'
]
export function sectionSlug(label: string) {
  return label === 'Demand' ? 'consumption' : label.toLowerCase().replace(/[ &/]+/g, '-')
}

export function nextPeriod(value: string, frequency: EnergyFrequency): string {
  const date = new Date(value)
  if (frequency === 'hourly') date.setUTCHours(date.getUTCHours() + 1)
  else if (frequency === 'daily' || frequency === 'weekly') date.setUTCDate(date.getUTCDate() + (frequency === 'weekly' ? 7 : 1))
  else date.setUTCMonth(date.getUTCMonth() + ({ monthly: 1, quarterly: 3, annual: 12 }[frequency]))
  return frequency === 'hourly' ? date.toISOString().replace('.000Z', '+00:00') : date.toISOString().slice(0, 10)
}

export function withGaps(points: EnergyPoint[], frequency: EnergyFrequency): EnergyPoint[] {
  const result: EnergyPoint[] = []
  points.forEach((point, index) => {
    const previous = points[index - 1]
    if (previous) {
      const expected = nextPeriod(previous.date, frequency)
      // One null marker breaks the line; do not allocate years of hourly placeholders.
      if (Date.parse(expected) < Date.parse(point.date)) result.push({ date: expected, value: null })
    }
    result.push(point)
  })
  return result
}

export function rangePoints<T extends EnergyPoint>(points: T[], range: string): T[] {
  const months = RANGE_MONTHS.find(([label]) => label === range)?.[1]
  if (!months || !points.length) return points
  // Anchor to the final source period, using exactly the same calendar rule as controls.
  const cutoff = monthsBefore(points.at(-1)!.date, months)
  return points.filter(point => Date.parse(point.date) >= cutoff)
}

export function existingViews(section: string, country?: string): Array<{ label: string; to: string }> {
  const links = []
  if (['shipping', 'activity'].includes(section) && (!country || country === 'SA')) {
    links.push({ label: 'Saudi shipping & infrastructure evidence →', to: '/physical' })
  }
  if (['drilling', 'activity'].includes(section) && (!country || country === 'US')) {
    links.push({ label: 'U.S. rig history →', to: '/rigs/oil' })
  }
  if (section === 'trade' && (!country || country === 'CN')) {
    links.push({ label: 'China customs trade →', to: '/china-trade' })
  }
  if (['products', 'inventories'].includes(section) && (!country || country === 'CN')) {
    links.push({ label: 'China product inventories →', to: '/china-products' })
  }
  return links
}
