import Papa from 'papaparse'
import { DatasetNotFoundError, readDatasetText } from '../storage/datasets.ts'
import { handleEvents } from '../research/events.ts'
import { weatherGasStorage } from './weather.ts'
import { NATIONAL_STORAGE, publishedGasStorage } from './gasStorage.ts'
import { dailyFront, frontSeries, runWeeklyPricePython, type DailyRow, type IntradayRow } from '../markets/weeklyPrice.ts'
import { addDays, sessionDateOf } from '../../shared/lib/weeklyPrice.ts'
import type { EventList, MarketEvent } from '../../shared/types/events.ts'
import type { GasReport, GasReportMove, GenerationContext, MonthlyGasSeries, NaturalGasBalance } from '../../shared/types/naturalGas.ts'
import { energyDb } from './energyDb.ts'
import { NotPublishedError } from '../infra/notPublished.ts'

async function loadGeneration(root: string, generation: number, signal?: AbortSignal) {
  const result = await energyDb(root).request<GenerationContext>('gas_generation', { generation }, signal)
  if (result.latest) {
    result.latest.ageHours = (Date.now() - Date.parse(result.latest.date)) / 3_600_000
  }
  return result
}

type CsvRow = Record<string, string>

function numeric(raw: string | undefined) {
  const value = raw?.trim() ? Number(raw) : NaN
  return Number.isFinite(value) ? value : null
}

async function loadMonthlyGas(root: string, generation: number, signal?: AbortSignal) {
  return energyDb(root).request<{ month: string | null; series: MonthlyGasSeries[] }>('gas_monthly', { generation }, signal)
}

async function loadBenchmarks(root: string, signal?: AbortSignal) {
  const csv = await readDatasetText(root, 'data/clean/world_bank/pink_sheet_gas.csv', { signal })
  const parsed = Papa.parse<CsvRow>(csv, { header: true, skipEmptyLines: true })
  const fields = ['observation_date', 'henry_hub', 'europe', 'japan_lng']
  if (parsed.errors.length || fields.some(field => !parsed.meta.fields?.includes(field))) {
    throw new Error('Invalid World Bank gas benchmark data')
  }
  return parsed.data.map(row => ({
    date: row.observation_date, henry_hub: numeric(row.henry_hub),
    europe: numeric(row.europe), japan_lng: numeric(row.japan_lng)
  }))
}

async function balanceInput<T>(load: () => Promise<T>, fallback: T, message: string) {
  try {
    return { data: await load(), error: null }
  } catch (error) {
    return { data: fallback, error: error instanceof NotPublishedError || error instanceof DatasetNotFoundError ? null : message }
  }
}

export async function loadNaturalGasBalance(root: string, signal?: AbortSignal): Promise<NaturalGasBalance> {
  // Resolve the common snapshot independently of any one gas dataset.
  const snapshot = energyDb(root).request<{ generation: number }>('generation', {}, signal)
    .then(({ generation }) => generation)
  const [storageInput, generationInput, balanceInputResult, benchmarkInput] = await Promise.all([
    balanceInput(async () => publishedGasStorage(root, undefined, await snapshot, signal),
      { generation: null, series: [], incomplete: [] }, 'Weekly gas storage is unavailable.'),
    balanceInput(async () => loadGeneration(root, await snapshot, signal),
      { daily: [], hourly: [], latest: null }, 'Gas-fired generation is unavailable.'),
    balanceInput(async () => loadMonthlyGas(root, await snapshot, signal),
      { month: null, series: [] }, 'Monthly gas balance is unavailable.'),
    balanceInput(() => loadBenchmarks(root, signal), [], 'World Bank gas benchmarks are unavailable.'),
  ])
  signal?.throwIfAborted()
  const { data: weekly } = storageInput
  const { data: generation } = generationInput
  const { data: balance } = balanceInputResult
  const regional = weekly.series.filter(item => item.id !== NATIONAL_STORAGE)
  const storage = new Map<string, Record<string, number | string | null>>()
  for (const { id, points } of regional) {
    for (const row of points) {
      const point = storage.get(row.date) ?? { date: row.date }
      point[id] = row.value
      storage.set(row.date, point)
    }
  }
  return {
    regionalStorage: {
      generation: weekly.generation,
      incomplete: weekly.series.filter(item => weekly.incomplete.includes(item.id)).map(item => item.label),
      series: regional.map(({ id, label }) => ({ id, label: label.split(' working')[0] })),
      points: [...storage].sort(([a], [b]) => a.localeCompare(b))
        .map<{ date: string } & Record<string, number | string | null>>(([date, point]) => ({ ...point, date }))
    },
    generation: generation.daily,
    generationHourly: generation.hourly,
    generationLatest: generation.latest,
    balance: balance.series,
    balanceMonth: balance.month,
    benchmarks: benchmarkInput.data,
    errors: {
      regionalStorage: storageInput.error,
      generation: generationInput.error,
      balance: balanceInputResult.error,
      benchmarks: benchmarkInput.error,
    },
  }
}

export function gasReportMoves(events: MarketEvent[], intraday: IntradayRow[], daily: DailyRow[], missingSessions: string[] = []): GasReportMove[] {
  const fronts = dailyFront(daily)
  const sessions = [...fronts.keys()].sort()
  const closes = new Map(daily.map(row => [`${row.session_date}/${row.contract_id}`, row.close]))
  const bars = frontSeries(intraday, false)
  const at = new Map(bars.map(bar => [bar.t, bar]))
  return events.flatMap(event => {
    const release = event.scheduled_at
    if (!release || event.released_basis === 'seen_before_schedule') return []
    const t0 = Date.parse(release)
    const session = sessionDateOf(release)
    const front = fronts.get(session)
    const previousSession = sessions.filter(date => date < session).at(-1)
    const prior = front && previousSession && !missingSessions.some(day => previousSession < day && day < session)
      ? closes.get(`${previousSession}/${front.contract_id}`) : null
    const before = at.get(new Date(t0 - 15 * 60_000).toISOString())
    const after = at.get(new Date(t0).toISOString())
    const intradayPair = before && after && before.contract === after.contract &&
      before.session === session && after.session === session && (!front || front.contract_id === after.contract)
    return [{
      date: event.reference_period,
      dailyContract: front?.contract_id ?? null,
      intradayContract: intradayPair ? after.contract : null,
      closeChange: prior != null && front ? front.close - prior : null,
      change15m: intradayPair ? after.c - before.c : null
    }]
  })
}

type PriceRows = { ok: true; data: { intraday: IntradayRow[]; daily: DailyRow[]; missingSessions: string[] } } | { ok: false; error: string }

export async function loadGasReport(root: string, signal?: AbortSignal): Promise<GasReport> {
  const [history, storage] = await Promise.all([
    handleEvents(root, 'GET', '/api/events/historical', new URLSearchParams({ type: 'eia_wngsr', limit: '156' }), undefined, undefined, signal) as Promise<EventList>,
    weatherGasStorage(root, signal).catch(() => null)
  ])
  const date = history.now.slice(0, 10)
  const oldest = history.events.at(-1)?.scheduled_at?.slice(0, 10) ?? date
  const prices = await runWeeklyPricePython(['-m', 'backend.markets.pricing.weekly_price_rows', 'NG', `${addDays(date, -21)}T00:00:00Z`,
    addDays(oldest, -7), date], root, undefined, signal)
    .then(stdout => JSON.parse(stdout) as PriceRows)
    .catch((): PriceRows => ({ ok: false, error: 'IBKR price history is temporarily unavailable.' }))
  signal?.throwIfAborted()
  const moves = new Map(prices.ok ? gasReportMoves(history.events, prices.data.intraday, prices.data.daily, prices.data.missingSessions)
    .map(row => [row.date, row]) : [])
  const comparisons = new Map(storage?.points.map(row => [row.date, row]))
  return {
    priceError: prices.ok ? null : 'IBKR price history is temporarily unavailable.',
    storageThrough: storage?.points.at(-1)?.date ?? null,
    rows: history.events.flatMap(event => {
      const metric = event.metrics.find(metric => metric.metric === 'gas_storage_change')
      if (metric?.actual == null) return []
      const comparison = comparisons.get(event.reference_period)
      return [{
        event,
        seasonalChange: comparison?.five_year_stock_change_bcf ?? null,
        stockDeviation: comparison?.deviation_bcf ?? null,
        moves: moves.get(event.reference_period) ?? null
      }]
    })
  }
}
