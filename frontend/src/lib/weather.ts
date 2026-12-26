import type { EnergySeries, EnergyPoint } from '../../shared/types/energy.ts'
import type { ForecastMetric, GfsForecast, WeatherCatalog, WeatherHistory, StormHistory, WeightedIndex, GasStorage } from '../../shared/types/weather.ts'
import { fetchJson } from './http.ts'
export const forecastRegions: Record<string, string> = {
  us: 'Lower 48', northeast: 'Northeast', midwest: 'Midwest', south: 'South', west: 'West', texas: 'Texas'
}
export const forecastObservationRegions: Record<string, string> = {
  us: 'us', northeast: 'us-northeast', midwest: 'us-midwest', texas: 'texas'
}
export const gfsCycleLabel = (id: string) => `${id.slice(0, 4)}-${id.slice(4, 6)}-${id.slice(6, 8)} ${id.slice(8)}:00 UTC`
export const gfsCycleStatus = { stored: 'Stored', missing: 'Missing after 12h', awaiting: 'Awaiting within 12h', scheduled: 'Before polling window' }

export function forecastChartPoints(
  daily: GfsForecast['regions'][string]['daily'], observed: WeatherHistory | null | undefined, metric: ForecastMetric
) {
  const observations = new Map(observed?.points.map(point => [point.date, point]))
  return daily.map(({ date, values, normal, prior }) => {
    const point = observations.get(date)
    const comparableBase = metric === 'temperature' || Math.abs((observed?.config.base_c ?? 0) * 1.8 + 32 - 65) < 0.02
    const raw = comparableBase ? point?.[metric] : null
    const actual = raw == null ? null : raw * 1.8 + (metric === 'temperature' ? 32 : 0)
    return {
      date, forecast: values[metric], normal: normal[metric], prior: prior?.[metric] ?? null,
      observed: actual, difference: actual == null ? null : values[metric] - actual,
      observationStations: actual == null ? null : point?.station_count
    }
  })
}

export const weatherRanges = ['1M', '3M', '6M', '1Y', '3Y', '5Y', 'MAX']
async function get<T>(path: string, signal?: AbortSignal): Promise<T> {
  return fetchJson<T>(`/api/energy/weather${path}`, { failure: 'Weather unavailable', signal })
}
export const weatherApi = {
  forecast: (cycle: string, signal?: AbortSignal) => get<GfsForecast | null>(cycle ? `/forecast?cycle=${encodeURIComponent(cycle)}` : '/forecast', signal),
  catalog: (signal?: AbortSignal) => get<WeatherCatalog>('', signal),
  history: (id: string, signal?: AbortSignal) => get<WeatherHistory | null>(`/regions/${encodeURIComponent(id)}`, signal),
  weighted: (id: string, signal?: AbortSignal) => get<WeightedIndex | null>(`/weighted/${encodeURIComponent(id)}`, signal),
  gasStorage: (signal?: AbortSignal) => get<GasStorage | null>('/gas-storage', signal),
  storms: (signal?: AbortSignal) => get<StormHistory>('/storms', signal)
}
export function comparisonCandidates(series: EnergySeries[], category: string) {
  return series.filter(s => {
    if (category === 'heating') return ['heating_gasoil', 'diesel_gasoil'].includes(s.product) && ['consumption', 'product_supplied'].includes(s.metric)
    if (category === 'gas') return s.commodity === 'gas' && ['consumption', 'storage', 'stocks'].includes(s.metric)
    if (category === 'distillate') return ['diesel_gasoil', 'heating_gasoil'].includes(s.product) && s.metric === 'stocks'
    if (category === 'gasoline') return s.product === 'gasoline' && ['consumption', 'product_supplied'].includes(s.metric)
    return false
  }).sort((a, b) => a.title.localeCompare(b.title))
}
export function comparisonPoints(points: EnergyPoint[], start: string, end: string) {
  return points.filter(p => p.date >= start && p.date <= end)
}
export function stormCategory(wind: number | null) {
  if (wind == null) return 'Intensity unavailable'
  if (wind < 34) return 'Below tropical-storm force'
  if (wind < 64) return 'Tropical-storm force'
  return `Hurricane force · category ${wind < 83 ? 1 : wind < 96 ? 2 : wind < 113 ? 3 : wind < 137 ? 4 : 5}`
}

// Null endpoints align the comparison's numeric time axis with the weather chart.
// They carry no inferred observations and never extend a line through a gap.
export function comparisonChartPoints(points: EnergyPoint[], start: string, end: string, frequency?: string) {
  const eligible = points.filter(p => frequency !== 'annual' || (start <= `${p.date.slice(0, 4)}-01-01` && end >= `${p.date.slice(0, 4)}-12-31`))
  const result = comparisonPoints(eligible, start, end).map(({ date, value }) => ({ date, value }))
  if (!result.length) return []
  if (result[0].date > start) result.unshift({ date: start, value: null })
  if (result.at(-1)!.date < end) result.push({ date: end, value: null })
  return result
}
