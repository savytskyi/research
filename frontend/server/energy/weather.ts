import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import { HttpRequestError } from '../infra/httpRequest.ts'
import { pythonCli } from '../infra/pythonCli.ts'
import { energyDb } from './energyDb.ts'
import { NotPublishedError } from '../infra/notPublished.ts'
import type { GfsForecast, WeatherCatalog, WeatherHealth, WeatherHistory, StormHistory, WeightedIndex, GasStorage } from '../../shared/types/weather.ts'

async function read<T>(root: string, path: string, fallback?: T): Promise<T> {
  try {
    return JSON.parse(await readFile(resolve(root, path), 'utf8')) as T
  }
  catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT' && fallback !== undefined) return fallback
    throw error
  }
}
async function state(root: string) {
  const health = await read<{
    status: string;
    checked_at?: string;
    regions: Record<string, WeatherHealth>;
    storms: WeatherHealth | null
  }>(
    root,
    'state/weather_sync.json',
    {
      status: 'not_synced',
      regions: {},
      storms: null
    }
  )
  if (health.status === 'running') {
    return {
      ...health,
      regions: Object.fromEntries(Object.entries(health.regions).map(([id, value]) => [
        id,
        {
          ...value,
          status: 'running'
        }
      ])),
      storms: {
        ...health.storms,
        status: 'running'
      }
    }
  }
  return health
}
export async function weatherCatalog(root: string): Promise<WeatherCatalog> {
  const [cfg, health] = await Promise.all([read<WeatherCatalog>(root, 'config/weather_regions.json'), state(root)])
  const cpc = await read<{ indices: WeightedIndex[] }>(root, 'data/clean/weather/cpc.json', { indices: [] })
  const regions = [...((cfg as WeatherCatalog & { supplemental?: { regions: WeatherCatalog['regions'] } }).supplemental?.regions || []), ...cfg.regions]
  return {
    ...cfg,
    regions,
    weighted: cpc.indices.map(({ points, ...index }) => {
      void points
      return index
    }),
    status: health.status,
    checked_at: health.checked_at,
    health: health.regions,
    storms: health.storms
  }
}
export async function weatherHistory(root: string, id: string): Promise<WeatherHistory | null> {
  if (!/^[a-z0-9-]+$/.test(id)) throw new HttpRequestError('Invalid weather region', 400)
  const catalog = await weatherCatalog(root)
  if (!catalog.regions.some(r => r.id === id)) throw new HttpRequestError('Unknown weather region', 404)
  const data = await read<WeatherHistory | null>(root, `data/clean/weather/${id}.json`, null)
  if (!data) return null
  if (data.schema_version !== 1 || data.region.id !== id || !Array.isArray(data.points)) throw new Error('Invalid weather snapshot')
  return { ...data, health: catalog.health[id] || null }
}
export async function weatherStorms(root: string): Promise<StormHistory> {
  const [data, health, cfg] = await Promise.all([
    read<StormHistory>(root, 'data/clean/weather/storms.json', { fetched_at: null, health: null, points: [], regions: [] }), state(root),
    read<{ storm_regions: StormHistory['regions'] }>(root, 'config/weather_regions.json')
  ])
  return { ...data, regions: data.regions.length ? data.regions : cfg.storm_regions, health: health.storms }
}

export async function weatherWeighted(root: string, id: string): Promise<WeightedIndex | null> {
  const data = await read<{
    indices: WeightedIndex[];
    normal_years: number[];
    normal_method: string;
    source_url: string
  } | null>(
    root,
    'data/clean/weather/cpc.json',
    null
  )
  const health = await state(root)
  const index = data?.indices.find(i => i.id === id)
  return index && data ? {
    ...index,
    normal_years: data.normal_years,
    normal_method: data.normal_method,
    source_url: data.source_url,
    health: health.regions.cpc || null
  } : null
}
export async function weatherGasStorage(root: string, signal?: AbortSignal): Promise<GasStorage | null> {
  try {
    const data = await energyDb(root).request<GasStorage | null>('gas_storage_weather', {}, signal)
    return data ? { ...data, health: data.source_health ?? null } : null
  } catch (error) {
    if (error instanceof NotPublishedError) return null
    throw error
  }
}

const forecastCli = pythonCli('GFS weather', { maxBuffer: 2 * 1024 * 1024, timeout: 10_000 })

export async function weatherForecast(root: string, cycle: string | null, signal?: AbortSignal) {
  if (cycle !== null && !/^\d{10}$/.test(cycle)) {
    throw new HttpRequestError('Invalid GFS edition', 400)
  }
  const output = await forecastCli(['-m', 'backend.collectors.weather.gfs_features', cycle || ''], root, undefined, signal)
  const forecast = JSON.parse(output) as GfsForecast | null
  if (cycle && !forecast) throw new HttpRequestError('GFS edition unavailable', 404)
  return forecast
}
