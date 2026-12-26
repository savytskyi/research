import { cotWeek, weeklyCot, adjacentCotReports } from '../../shared/lib/cotChanges.ts'
import Papa from 'papaparse'
import { publisherMacro } from '../macro/publisherMacro.ts'
import { subMonths, subYears } from 'date-fns'
import { percentile, zScore } from '../../shared/lib/stats.ts'
import {
  compounded, dayBefore, daysBetween, markets, monthDifference, pct, realizedVolatility, symbols,
  type Curve, type Development, type History, type MarketRow, type Position, type Quote, type ReturnPoint,
  type Benchmark, type Point, type Snapshot, type Symbol, type Volatility,
} from '../../shared/commodities/screenerData.ts'
import { curveSnapshots, futuresUnit, runChartBarsPython, type DailyBarRow, type ChartBar } from '../charts/chartBars.ts'
import { frontSeries, type IntradayRow } from './weeklyPrice.ts'
import { selectDatasets } from '../storage/datasets.ts'
import { NATIONAL_STORAGE, publishedGasStorage } from '../energy/gasStorage.ts'
import { fileStamp } from '../infra/fileStamp.ts'
import { loadOptionsVolatility } from '../options/optionsVolatility.ts'
import { optionsRoot, runPython as runOptionsPython } from '../options/optionsAnalytics.ts'
import { databaseInputs } from '../storage/storagePaths.ts'

type BarRow = DailyBarRow & { product: Symbol }
type QuoteRow = {
  product: Symbol; contract_id: string; unit: string; price: number; price_at: string; quote_status: string | null
  price_type: 'live' | 'delayed' | 'settlement'; trading_date: string; source: string; price_source: string | null
}
type Front = { bars: ChartBar[]; missingSessions: string[] }
type Futures = { front: Partial<Record<Symbol, Front>>; bars: BarRow[]; quotes: QuoteRow[]; intraday: Array<IntradayRow & { product: Symbol }> }
const session = (bar: { t: string }) => bar.t.slice(0, 10)
const isNumber = (value: unknown): value is number => typeof value === 'number' && Number.isFinite(value)
const number = (value?: string) => value?.trim() && Number.isFinite(Number(value)) ? Number(value) : null
const iso = (date: Date) => date.toISOString().slice(0, 10)
const dateOf = (date: string) => new Date(date + 'T12:00:00Z')
const fmt = (value: number) => value.toFixed(1)

let futuresCache: { key: string; value: Promise<Futures> } | undefined
async function loadFutures(root: string) {
  const key = JSON.stringify([root, await Promise.all((await databaseInputs(root, 'ibkr')).map(fileStamp))])
  if (futuresCache?.key !== key) {
    const value = runChartBarsPython(['-m', 'backend.markets.pricing.chart_bars_rows', 'screener', ...symbols], root).then(stdout => {
      const result = JSON.parse(stdout) as { ok: true; data: Futures } | { ok: false; error: string }
      if (!result.ok) throw new Error(result.error)
      return result.data
    })
    futuresCache = { key, value }
    value.catch(() => {
      if (futuresCache?.value === value) futuresCache = undefined
    })
  }
  return futuresCache.value
}

const cotPath = 'data/clean/cftc/cftc_disaggregated_all.csv'
const icePath = 'data/clean/cftc/brent_ice.csv'
const cotCode = 'CFTC_Contract_Market_Code'
const codes = symbols.flatMap(symbol => markets[symbol].cot ?? [])
const cotColumns = [cotCode, 'observation_date', 'M_Money_Positions_Long_All', 'M_Money_Positions_Short_All', 'Open_Interest_All']

export function positionHistory(rows: Array<Omit<Position, 'rank'>>, all: boolean): Position[] {
  return rows.map((row, i) => {
    if (!all && i !== rows.length - 1) return { ...row, rank: null }
    const start = dayBefore(row.date, 3 * 365)
    const values: number[] = []
    for (let j = i; j >= 0 && rows[j].date >= start; j--) {
      const value = rows[j].share
      if (value != null) values.push(value)
    }
    return { ...row, rank: values.length >= 104 ? percentile(row.share, values) : null }
  })
}

async function loadPositions(root: string) {
  const [cftc, ice] = await selectDatasets(root, [
    { path: cotPath, columns: cotColumns, where: {
      [cotCode]: codes.flatMap(code => [...new Set([code, String(Number(code)), code + '.0', Number(code) + '.0'])]),
    } },
    { path: icePath, columns: ['observation_date', 'managed_money_net', 'open_interest'] },
  ])
  const map = new Map<string, Map<string, Omit<Position, 'rank'>>>()
  function add(code: string, date: string, net: number | null, oi: number | null) {
    if (!/^\d{4}-\d{2}-\d{2}$/.test(date) || (oi == null && net == null)) return
    const reports = map.get(code) ?? new Map()
    reports.set(date, { date, net, oi, share: net != null && oi != null && oi > 0 ? 100 * net / oi : null })
    map.set(code, reports)
  }
  const parse = (csv: string | null) => csv ? Papa.parse<Record<string, string>>(csv, { header: true, skipEmptyLines: true }).data : []
  for (const row of parse(cftc)) {
    const code = row[cotCode]?.replace(/\.0$/, '').padStart(6, '0')
    const long = number(row.M_Money_Positions_Long_All), short = number(row.M_Money_Positions_Short_All)
    if (code) add(code, row.observation_date, long != null && short != null ? long - short : null, number(row.Open_Interest_All))
  }
  for (const row of parse(ice)) add('ICE', row.observation_date, number(row.managed_money_net), number(row.open_interest))
  return (symbol: Symbol) => [...(map.get(markets[symbol].cot ?? 'ICE')?.values() ?? [])].sort((a, b) => a.date.localeCompare(b.date))
}

async function loadIv(root: string, symbol: Symbol): Promise<Volatility | null> {
  const data = await loadOptionsVolatility(root, symbol)
  if (!('latest' in data) || !data.latest) return null
  const metrics = data.metrics?.constantMaturity as { atmIv?: { days?: number; value?: number; status?: string } } | undefined
  const atm = metrics?.atmIv
  return atm?.status === 'ok' && atm.days === 30 && isNumber(atm.value)
    ? { value: atm.value, at: data.latest.timestamp, method: 'Published 30-day ATM futures-options IV' } : null
}

export function dailyReturns({ bars, missingSessions }: Front, rows: DailyBarRow[]) {
  const prices = new Map(rows.map(row => [row.session_date + '|' + row.contract_id, row.close]))
  const daily: ReturnPoint[] = []
  for (let i = 1; i < bars.length; i++) {
    const current = bars[i], previous = session(bars[i - 1]), date = session(current)
    const base = prices.get(previous + '|' + current.contract)
    const change = isNumber(base) ? pct(current.c, base) : null
    if (change != null && !missingSessions.some(day => previous < day && day < date)) daily.push([date, change, previous])
  }
  return { bars, daily }
}

export function trailingReturns(daily: ReturnPoint[], through: string) {
  const out: ReturnPoint[] = []
  for (let i = daily.length - 1; i >= 0 && daily[i][0] === through; i--) {
    out.push(daily[i])
    through = daily[i][2]
  }
  return out.reverse()
}

function performance(daily: ReturnPoint[], through: string): MarketRow['returns'] {
  function since(target: string) {
    const first = daily.findIndex(point => point[0] > target)
    if (first < 0 || daily[first][2] > target || daysBetween(daily[first][2], target) > 5) return null
    return compounded(daily.slice(first).map(point => point[1]))
  }
  return {
    '1D': daily.at(-1)?.[1] ?? null,
    '1W': since(dayBefore(through, 7)),
    '1M': since(iso(subMonths(dateOf(through), 1))),
    YTD: since((Number(through.slice(0, 4)) - 1) + '-12-31'),
    '1Y': since(iso(subYears(dateOf(through), 1))),
  }
}

function curves(rows: DailyBarRow[]) {
  const latest = rows.reduce((last, row) => row.session_date > last ? row.session_date : last, '')
  if (!latest) return []
  const start = dayBefore(latest, 45)
  return curveSnapshots(rows.filter(row => row.session_date >= start &&
    row.expiration_date.replace(/-/g, '').slice(0, 8) >= row.session_date.replace(/-/g, ''))).snapshots
}

function quoteOf(row: QuoteRow | undefined, close: Quote | null, intraday: IntradayRow[]) {
  const bar = frontSeries(intraday, false).at(-1)
  const latest: Quote | null = bar && bar.session > (close?.date ?? '') ? {
    price: bar.c, date: bar.session, at: new Date(Date.parse(bar.t) + 15 * 60_000).toISOString(),
    contract: bar.contract, kind: 'intraday', source: 'IBKR 15-minute TRADES bar close',
  } : close
  if (!row || !isNumber(row.price) || row.trading_date < (latest?.date ?? '') ||
      (bar && latest?.kind === 'intraday' && Date.parse(row.price_at) < Date.parse(latest.at))) return latest
  return {
    price: row.price, date: row.trading_date, at: row.price_at, contract: row.contract_id,
    kind: row.quote_status === 'frozen' ? 'frozen' as const : row.quote_status === 'delayed' ? 'delayed' as const : row.price_type,
    source: [row.source, row.price_source].filter(Boolean).join(' · ')
  }
}

function priceStats(symbol: Symbol, rows: BarRow[], frontBars: Front, quote: QuoteRow | undefined, intraday: IntradayRow[]) {
  const { bars, daily } = dailyReturns(frontBars, rows)
  const latest = bars.at(-1)
  const through = latest ? session(latest) : null
  const trailing = through ? trailingReturns(daily, through) : []
  const historyStart = through ? dayBefore(through, 364) : ''
  const range = bars.filter(bar => session(bar) >= historyStart)
  const covered = latest != null && through != null && range.length >= 230 && session(bars[0]) <= historyStart
  const highs = range.map(bar => bar.h).filter(isNumber), lows = range.map(bar => bar.l).filter(isNumber)
  const close: Quote | null = latest && through ? {
    price: latest.c, date: through, at: through, contract: latest.contract, kind: 'historical', source: 'IBKR daily TRADES'
  } : null
  const last = curves(rows)
  const curve = last[0]
  const [front, next] = curve?.points ?? []
  const spread = next ? pct(next.close, front.close) : null
  const rv = trailing.length >= 21 ? realizedVolatility(trailing.slice(-21).map(point => point[1])) : null
  return {
    daily, trailing, latestCurve: curve ? { date: curve.session, points: curve.points } satisfies Curve : null,
    priorCurve: last.find(item => item.id === 'week') ?? null,
    summary: {
      symbol,
      unit: futuresUnit(symbol),
      session: through,
      quote: quoteOf(
        quote,
        close,
        intraday
      ),
      volume: isNumber(latest?.v) && latest.v >= 0 ? latest.v : null,
      returns: through ? performance(trailing, through) : { '1D': null, '1W': null, '1M': null, YTD: null, '1Y': null },
      rv,
      fromHigh: covered && highs.length >= 230 ? pct(latest.c, Math.max(...highs)) : null,
      fromLow: covered && lows.length >= 230 ? pct(latest.c, Math.min(...lows)) : null,
      curve: curve && next ? { date: curve.session, spread, monthGap: monthDifference(front.month, next.month) } : null,
    },
  }
}

function developments(row: MarketRow, price: ReturnType<typeof priceStats>, positions: Position[], today: string) {
  const out: Development[] = []
  const add = (topic: string, date: string, detail: string) => out.push({ symbol: row.symbol, topic, date, detail })
  const { trailing, latestCurve, priorCurve } = price
  if (row.session && daysBetween(row.session, today) <= 7 && trailing.length >= 61) {
    const previous = trailing.slice(-61, -1).map(point => point[1])
    const last = trailing.at(-1)![1]
    const z = zScore(last, previous)
    if (z != null && Math.abs(z) >= 2.5) add('Price move', row.session, `${fmt(last)}% daily return, ${fmt(z)}σ vs prior 60 returns`)
    if (trailing.length >= 84 && row.rv != null) {
      const earlier = trailing.slice(-84, -21).map(point => point[1])
      const baseline = [0, 21, 42].map(i => realizedVolatility(earlier.slice(i, i + 21))!)
      if (row.rv > 1.5 * Math.max(...baseline)) add('Volatility', row.session,
        `${fmt(row.rv)}% realized vol, over 1.5× each of the prior three windows`)
    }
  }
  const pos = positions.at(-1)
  if (pos && daysBetween(pos.date, today) <= 21) {
    if (pos.rank != null && (pos.rank >= 95 || pos.rank <= 5)) add(
      'Positioning extreme',
      pos.date,
      `Managed-money net share of open interest at the ${fmt(pos.rank)}th percentile of its 3-year range`
    )
    const changes = weeklyCot(positions, !markets[row.symbol].cot).filter(p => cotWeek(pos.date) - cotWeek(p.date) <= 53).flatMap((point, i, points) => {
      const prev = points[i - 1]
      return prev?.share != null && point.share != null && adjacentCotReports(prev.date, point.date)
        ? [{ date: point.date, value: point.share - prev.share }] : []
    })
    const last = changes.at(-1)
    if (last?.date === pos.date && changes.length >= 27) {
      const z = zScore(last.value, changes.slice(0, -1).map(point => point.value))
      if (z != null && Math.abs(z) >= 2.5) add(
        'Positioning change',
        pos.date,
        `${fmt(last.value)} pp weekly change in net share, ${fmt(z)}σ vs prior weekly changes`
      )
    }
  }
  if (latestCurve && priorCurve && row.curve?.spread != null && daysBetween(latestCurve.date, today) <= 7 &&
      daysBetween(priorCurve.session, latestCurve.date) <= 12) {
    const [near, far] = latestCurve.points
    const thenNear = priorCurve.points.find(point => point.month === near.month)
    const thenFar = priorCurve.points.find(point => point.month === far.month)
    const then = thenNear && thenFar ? pct(thenFar.close, thenNear.close) : null
    const now = row.curve.spread
    if (then != null) {
      const flipped = then * now < 0
      if (flipped || Math.abs(now - then) >= 2) add(flipped ? 'Curve reversal' : 'Curve slope change', latestCurve.date,
        `${near.month} to ${far.month}: ${fmt(then)}% to ${fmt(now)}% since ${priorCurve.session}`)
    }
  }
  return out
}

export async function loadCommodityScreener(root: string, view: 'snapshot' | 'history' | 'developments') {
  const warnings: string[] = []
  const today = iso(new Date())
  const [futures, positions, ivs, gas] = await Promise.all([
    loadFutures(root).catch(() => {
      warnings.push('IBKR futures data is temporarily unavailable.')
      return { bars: [], quotes: [], intraday: [], front: {} } as Futures
    }),
    loadPositions(root).catch(() => {
      warnings.push('Weekly positioning data is temporarily unavailable.')
      return () => []
    }),
    view === 'snapshot' ? Promise.all(symbols.map(symbol => loadIv(root, symbol).catch(() => {
      warnings.push(`Published options IV is temporarily unavailable for ${symbol}.`)
      return null
    }))) : [],
    view === 'developments' ? gasStorageDevelopment(root, today).catch(() => {
      warnings.push('Natural gas storage data is temporarily unavailable.')
      return []
    }) : [],
  ])
  const items = symbols.map((symbol, i) => {
    const bars = futures.bars.filter(row => row.product === symbol)
    const price = priceStats(symbol, bars, futures.front[symbol] ?? { bars: [], missingSessions: [] }, futures.quotes.find(quote => quote.product === symbol),
      view === 'snapshot' ? futures.intraday.filter(bar => bar.product === symbol) : [])
    const reported = positionHistory(weeklyCot(positions(symbol), !markets[symbol].cot, true), view === 'history')
    const row: MarketRow = { ...price.summary, iv: ivs[i] ?? null, position: reported.at(-1) ?? null }
    return { row, reported, price }
  })
  if (view === 'snapshot') return { rows: items.map(item => item.row), warnings } satisfies Snapshot
  if (view === 'history') return { markets: items.map(({ row, reported, price }): History => ({
    symbol: row.symbol, daily: price.daily, curve: price.latestCurve, positions: reported,
  })), warnings }
  return { developments: [...gas, ...items.flatMap(({ row, reported, price }) => developments(row, price, reported, today))]
    .sort((a, b) => b.date.localeCompare(a.date)), warnings }
}

const benchmarks: Array<[Symbol, string, string, string, 'period' | 'observation_date', boolean]> = [
  ['CL', 'EIA WTI spot', 'eia/pricing_wti_spot', 'value', 'period', true],
  ['BZ', 'EIA Brent spot', 'eia/pricing_brent_spot', 'value', 'period', true],
  ['HO', 'EIA NY Harbor ULSD spot', 'eia/pricing_nyh_diesel', 'value', 'period', true],
  ['RB', 'EIA NY Harbor conventional gasoline spot', 'eia/pricing_nyh_gasoline', 'value', 'period', true],
  ['NG', 'EIA Henry Hub spot', 'eia/pricing_henry_hub_spot', 'value', 'period', true],
  ['GC', 'World Bank gold benchmark', 'world_bank/pink_sheet_metals', 'gold', 'observation_date', false],
  ['SI', 'World Bank silver benchmark', 'world_bank/pink_sheet_metals', 'silver', 'observation_date', false],
  ['ZC', 'World Bank corn benchmark', 'world_bank/pink_sheet_grains', 'corn', 'observation_date', false],
  ['ZW', 'World Bank US SRW wheat benchmark', 'world_bank/pink_sheet_grains', 'wheat', 'observation_date', false],
  ['ZS', 'World Bank soybeans benchmark', 'world_bank/pink_sheet_grains', 'soybeans', 'observation_date', false],
]

export async function loadCommodityBenchmarks(root: string) {
  const [csvs, copper] = await Promise.all([
    selectDatasets(root, benchmarks.map(([, , file, value, date]) => ({
      path: `data/clean/${file}.csv`, columns: [value, date],
    }))),
    publisherMacro(root, 'imf_commodity_prices', 'G001.PCOPP.USD.M'),
  ])
  const currentMonth = iso(new Date()).slice(0, 7)
  const data = benchmarks.map(([symbol, name, , field, dateField, daily], i): Benchmark => {
    const csv = csvs[i]
    if (!csv) return { symbol, name, monthly: [] }
    const rows = Papa.parse<Record<string, string>>(csv, { header: true, skipEmptyLines: true }).data
    const months = new Map<string, { sum: number; count: number }>()
    for (const row of rows) {
      const month = row[dateField]?.slice(0, 7)
      const value = number(row[field])
      if (!month || month >= currentMonth || value == null) continue
      const entry = months.get(month) ?? { sum: 0, count: 0 }
      months.set(month, { sum: entry.sum + value, count: entry.count + 1 })
    }
    const monthly: Point[] = [...months].sort(([a], [b]) => a.localeCompare(b))
      .flatMap(([month, { sum, count }]) => count >= (daily ? 15 : 1) ? [[month + '-01', sum / count]] : [])
    return { symbol, name, monthly }
  })
  data.push({
    symbol: 'HG', name: 'IMF copper benchmark',
    monthly: (copper?.points ?? []).flatMap(({ date, value }) =>
      value != null && date.slice(0, 7) < currentMonth ? [[date, value]] : []),
  })
  return { benchmarks: data }
}

async function gasStorageDevelopment(root: string, today: string): Promise<Development[]> {
  const { series } = await publishedGasStorage(root, NATIONAL_STORAGE)
  const rows = (series[0]?.points ?? []).flatMap(row => row.value == null ? [] : [{ date: row.date, value: row.value }])
  const changes = rows.flatMap((row, i) => i > 0 && daysBetween(rows[i - 1].date, row.date) === 7
    ? [{ date: row.date, value: row.value - rows[i - 1].value }] : [])
  const last = changes.at(-1)
  if (!last || last.date !== rows.at(-1)?.date || daysBetween(last.date, today) > 21) return []
  const reference = changes.filter(point => {
    const age = daysBetween(point.date, last.date)
    const year = Math.round(age / 365.25)
    return year >= 1 && year <= 5 && Math.abs(age - year * 365.25) <= 14
  })
  const z = reference.length >= 15 ? zScore(last.value, reference.map(point => point.value)) : null
  return z != null && Math.abs(z) >= 2.5 ? [{
    symbol: 'NG', topic: 'Gas storage', date: last.date, path: '/eia/gas-storage',
    detail: `EIA Lower 48 working gas changed by ${last.value} Bcf, ${fmt(z)}σ vs the same seasonal window over 5 years`,
  }] : []
}

let ivCache: { key: string; value: Promise<{ values: Partial<Record<Symbol, Volatility>> }> } | undefined
export async function loadCommodityOptionIv(root: string) {
  const key = JSON.stringify([root, await Promise.all((await databaseInputs(optionsRoot(root), 'options')).map(fileStamp))])
  if (ivCache?.key !== key) {
    const value = runOptionsPython(['-m', 'backend.markets.options.api', 'commodity-atm', JSON.stringify({
      symbols: symbols.join(','),
    })], root).then(stdout => {
      const result = JSON.parse(stdout) as {
        ok: boolean; data?: { values?: Partial<Record<Symbol, Volatility>> }; error?: string
      }
      if (!result.ok) throw new Error(result.error ?? 'Commodity IV is unavailable')
      return { values: result.data?.values ?? {} }
    })
    ivCache = { key, value }
    value.catch(() => {
      if (ivCache?.value === value) ivCache = undefined
    })
  }
  return ivCache.value
}
