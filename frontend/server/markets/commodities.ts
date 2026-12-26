import { readFile } from 'node:fs/promises'
import { resolve } from 'node:path'
import Papa from 'papaparse'
import { loadGasReport, loadNaturalGasBalance } from '../energy/naturalGas.ts'
import { loadCommodityBenchmarks, loadCommodityOptionIv, loadCommodityScreener } from './commodityScreener.ts'
import type { SeriesResponse } from '../../shared/types/data.ts'
import { loadFuturesContracts, futuresUnit, runChartBarsPython } from '../charts/chartBars.ts'
import { readDatasetTextOrNull, readDatasetTexts } from '../storage/datasets.ts'
import { loadBankParticipation } from '../research/bankParticipation.ts'
import { publisherMacro } from '../macro/publisherMacro.ts'

export const COMMODITIES_API = '/api/commodities/'
type BenchmarkResponse = SeriesResponse & { syncStatus: string | null }

export function loadCopperBenchmark(root: string) {
  return loadImfBenchmark(root, 'copper_monthly')
}

const imfKeys: Record<string, string> = {
  copper_monthly: 'PCOPP', corn_monthly: 'PMAIZMT', wheat_monthly: 'PWHEAMT', soybeans_monthly: 'PSOYB',
}

async function loadImfBenchmark(root: string, dataset: string): Promise<BenchmarkResponse> {
  const code = imfKeys[dataset]
  const direct = await publisherMacro(root, 'imf_commodity_prices', `G001.${code}.USD.M`)
  if (direct) return {
    meta: { id: dataset, source: 'International Monetary Fund, Primary Commodity Prices', sourceShort: 'IMF',
      sourceCode: code, frequency: 'monthly', unit: 'USD/tonne', availableDate: null, checkedAt: direct.checkedAt,
      availabilityQuality: 'Latest IMF edition. Historical release dates require separate evidence.' },
    syncStatus: direct.syncStatus,
    points: direct.points,
  }
  return {
    meta: {
      id: dataset, source: 'International Monetary Fund, Primary Commodity Prices', sourceShort: 'IMF',
      sourceCode: code, frequency: 'monthly', unit: 'USD/tonne', availableDate: null,
      availabilityQuality: 'Current IMF benchmark unavailable. The direct feed requires permission and opt-in.',
    },
    syncStatus: 'unavailable',
    points: [],
  }
}

function seriesObservations(csv: string | null | undefined, code: string, frequency: 'monthly' | 'daily' = 'monthly') {
  const parsed = csv == null ? null : Papa.parse<Record<string, string>>(csv, { header: true, skipEmptyLines: true })
  if (parsed && (parsed.errors.length || !['observation_date', code].every(field => parsed.meta.fields?.includes(field)))) {
    throw new Error('Stored benchmark has invalid columns or rows')
  }
  let previousDate = ''
  return (parsed?.data ?? []).map(row => {
    const date = row.observation_date
    const datePattern = frequency === 'monthly' ? /^\d{4}-(0[1-9]|1[0-2])-01$/ : /^\d{4}-\d{2}-\d{2}$/
    if (!datePattern.test(date) || date <= previousDate) {
      throw new Error(`Stored benchmark has invalid or unordered ${frequency === 'monthly' ? 'months' : 'dates'}`)
    }
    previousDate = date
    const raw = row[code]?.trim()
    const value = raw && raw !== '.' ? Number(raw) : null
    if (value != null && !Number.isFinite(value)) throw new Error('Stored benchmark has an invalid value')
    return { date, value, firstSeen: row.first_seen_at || null }
  })
}

async function readOptionalJson<T>(path: string): Promise<T | null> {
  try {
    return JSON.parse(await readFile(path, 'utf8'))
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null
    throw error
  }
}

export async function loadPreciousMetalBenchmark(root: string, metal: 'gold' | 'silver') {
  return loadPinkSheetBenchmark(root, metal)
}

async function loadPinkSheetBenchmark(root: string, product: string): Promise<BenchmarkResponse> {
  const metals = product === 'gold' || product === 'silver'
  const [csv, state] = await Promise.all([
    readDatasetTextOrNull(root, `data/clean/world_bank/pink_sheet_${metals ? 'metals' : 'grains'}.csv`),
    readOptionalJson<{ last_success_at?: string; status?: string; grain_error?: string }>(resolve(root, 'state/world_bank_pink_sheet.json'))
  ])
  return {
    meta: {
      id: product, source: 'World Bank Pink Sheet', sourceShort: 'World Bank', sourceCode: product === 'wheat' ? 'Wheat, US SRW' : product,
      frequency: 'monthly', unit: metals ? 'USD/troy oz' : 'USD/tonne', checkedAt: state?.last_success_at ?? null
    },
    syncStatus: !metals && state?.grain_error ? 'error' : state?.status ?? null,
    points: seriesObservations(csv, product).map(({ date, value }) => ({ date, value }))
  }
}

const metalsFactors = {
  real: ['real_yield_10y_daily', 'DFII10', '10-year U.S. real yield', '%'],
  nominal: ['treasury_yield_10_daily', 'DGS10', '10-year U.S. nominal yield', '%'],
  breakeven: ['inflation_breakeven_10y_daily', 'T10YIE', '10-year U.S. breakeven inflation', '%'],
  dollar: ['broad_usd_index_daily', 'DTWEXBGS', 'Broad U.S. dollar index', 'index'],
} as const

type MetalsPublication = {
  points: Record<string, unknown[]>
  revisions: Array<{ metal: string; metric: string; period: string }>
  market?: Record<string, string | null>
}

function readMetalsPublication(root: string) {
  return readOptionalJson<MetalsPublication>(resolve(root, 'state/metals_charts.json'))
}

async function loadMetalsRelationships(root: string) {
  const metalsPath = 'data/clean/world_bank/pink_sheet_metals.csv'
  const publisherPath = (file: string) => `data/clean/us_macro/${file}.csv`
  const factors = Object.entries(metalsFactors)
  const published = await readMetalsPublication(root)
  const csv = published?.market && Object.hasOwn(published.market, metalsPath) &&
    factors.some(([, [file]]) => Object.hasOwn(published.market!, publisherPath(file))) ? published.market
    : await readDatasetTexts(root, [metalsPath, ...factors.map(([, [file]]) => publisherPath(file))])
  const daily = Object.fromEntries(factors.map(([id, [file, code]]) =>
    [id, seriesObservations(csv[publisherPath(file)], code, 'daily')]))
  // Older publications predate T10YIE. Reconstruct the spread only from same-day collected yields.
  const derivedBreakeven = !daily.breakeven.some(point => point.value != null)
  if (derivedBreakeven) {
    const real = new Map(daily.real.map(point => [point.date, point.value]))
    daily.breakeven = daily.nominal.map(point => {
      const realYield = real.get(point.date)
      return { ...point, value: point.value != null && realYield != null ? point.value - realYield : null }
    })
  }
  const currentMonth = new Date().toISOString().slice(0, 7)
  const benchmark = (name: 'gold' | 'silver') => seriesObservations(csv[metalsPath], name)
    .filter(point => point.date.slice(0, 7) < currentMonth)
    .map(({ date, value }) => ({ date, value }))
  return {
    gold: benchmark('gold'), silver: benchmark('silver'),
    factors: factors.map(([id, [, code, name, unit]]) => {
      const months = new Map<string, { sum: number; count: number }>()
      let latestObservation: string | null = null
      for (const point of daily[id]) {
        const month = point.date.slice(0, 7)
        if (point.value == null || month >= currentMonth) continue
        latestObservation = point.date
        const value = months.get(month) ?? { sum: 0, count: 0 }
        months.set(month, { sum: value.sum + point.value, count: value.count + 1 })
      }
      return { id, code, name, unit, latestObservation, derived: id === 'breakeven' && derivedBreakeven, points: [...months].map(([month, value]) => ({
        date: `${month}-01`, value: value.sum / value.count
      })) }
    })
  }
}

type FuturesState = {
  checked_at?: string
  started_at?: string
  status?: string
  error?: string
  expected_session?: string
  products?: Record<string, {
    status?: string; error?: string; commodity_deferred?: number; deferred?: number; backfill_deferred?: number
  }>
}

export function dailyFuturesStatus(product: string, oil: FuturesState | null, commodity: FuturesState | null) {
  const runs = [oil, commodity].filter(state => state?.started_at
    && (state.products?.[product] || state.status === 'failed' || state.status === 'partial'))
    .sort((a, b) => (b?.started_at ?? '').localeCompare(a?.started_at ?? ''))
  const latest = runs[0]
  const item = latest?.products?.[product]
  const backfill = runs.find(state => state?.products?.[product]?.backfill_deferred !== undefined
    || state?.products?.[product]?.status === 'ok')?.products?.[product]?.backfill_deferred ?? 0
  return {
    checkedAt: latest?.checked_at ?? null, status: item?.status ?? latest?.status ?? null,
    error: item?.error ?? latest?.error ?? null, deferred: (item?.commodity_deferred ?? item?.deferred ?? 0) + backfill,
    expectedSession: latest?.expected_session ?? oil?.expected_session ?? commodity?.expected_session ?? null
  }
}

async function futuresCoverage(root: string, product: string, signal?: AbortSignal) {
  const [contracts, oilDaily, commodityDaily, intraday, config] = await Promise.all([
    loadFuturesContracts(root, product, undefined, signal),
    readOptionalJson<FuturesState>(resolve(root, 'state/futures_history.json')),
    readOptionalJson<FuturesState>(resolve(root, 'state/futures_commodity_history.json')),
    readOptionalJson<FuturesState>(resolve(root, 'state/futures_intraday.json')),
    readOptionalJson<{ sources?: Array<{ type?: string; enabled?: boolean; products?: Record<string, { enabled?: boolean }> }> }>(
      resolve(root, 'config/contract_prices.json'))
  ])
  const { expectedSession, ...daily } = dailyFuturesStatus(product, oilDaily, commodityDaily)
  const source = config?.sources?.find(item => item.type === 'ibkr')
  const disabled = source?.enabled === false || source?.products?.[product]?.enabled === false
  const status = (state: FuturesState | null) => {
    if (disabled) return { checkedAt: null, status: 'disabled', error: null, deferred: 0 }
    const item = state?.products?.[product]
    return {
      checkedAt: state?.checked_at ?? null, status: item?.status ?? state?.status ?? null,
      error: item?.error ?? state?.error ?? null, deferred: item?.commodity_deferred ?? item?.deferred ?? 0
    }
  }
  return {
    contracts, unit: futuresUnit(product), expectedSession,
    daily: disabled ? status(null) : daily, intraday: status(intraday)
  }
}

export async function loadCommodities(root: string, path: string, query = new URLSearchParams(), signal?: AbortSignal) {
  if (path === 'natural-gas/storage-reports') return loadGasReport(root, signal)
  if (path === 'natural-gas/balance') return loadNaturalGasBalance(root, signal)
  if (path === 'option-iv') return loadCommodityOptionIv(root)
  if (path === 'seasonality') return loadCommodityBenchmarks(root)
  if (path === 'snapshot' || path === 'history' || path === 'developments') return loadCommodityScreener(root, path)
  const bankReport = /^(gold|silver)\/bank-participation$/.exec(path)
  if (bankReport) return loadBankParticipation(root, bankReport[1] === 'gold' ? 'GC' : 'SI')
  const metals = /^(copper|gold|silver)\/fundamentals$/.exec(path)
  if (metals) {
    const metric = query.get('metric')
    const period = query.get('period')
    if ((metric !== null || period !== null) &&
        (!metric || !period || !/^[a-z_]{1,40}$/.test(metric) || !/^\d{4}-\d{2}-\d{2}$/.test(period))) {
      throw new Error('Invalid metals revision request')
    }
    const published = await readMetalsPublication(root)
    if (published) {
      return metric && period
        ? { points: [], revisions: published.revisions.filter(row =>
            row.metal === metals[1] && row.metric === metric && row.period === period) }
        : { points: published.points[metals[1]] ?? [], revisions: [] }
    }
    return { points: [], revisions: [] }
  }
  if (/^(gold|silver)\/relationships$/.test(path)) return loadMetalsRelationships(root)
  const agriculture = /^(corn|wheat|soybeans)\/fundamentals$/.exec(path)
  if (agriculture) {
    const source = query.get('source') ?? 'wasde'
    const region = query.get('region') ?? ''
    if (!/^(wasde|psd|crop_progress|export_sales|quick_stats)$/.test(source) || region.length > 100) {
      throw new Error('Agriculture dataset not found')
    }
    const result = await runChartBarsPython(['-m', 'backend.markets.agriculture.read', '--', agriculture[1], source, region], root, undefined, signal)
    return JSON.parse(result) as { regions: string[]; region: string; points: unknown[]; sources: string[] }
  }
  const grain = /^(corn|wheat|soybeans)\/benchmark$/.exec(path)
  if (grain) return ['imf', 'fred'].includes(query.get('source') ?? '')
    ? loadImfBenchmark(root, `${grain[1]}_monthly`) : loadPinkSheetBenchmark(root, grain[1])
  if (path === 'copper/benchmark') return loadCopperBenchmark(root)
  const benchmark = /^(gold|silver)\/benchmark$/.exec(path)
  if (benchmark) return loadPreciousMetalBenchmark(root, benchmark[1] as 'gold' | 'silver')
  const futures = /^futures\/(NG|HG|GC|SI|ZC|ZW|ZS)\/coverage$/.exec(path)
  if (futures) return futuresCoverage(root, futures[1], signal)
  throw new Error('Commodities data route not found')
}
