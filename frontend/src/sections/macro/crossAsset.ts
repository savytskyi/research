import type { MarketReturns } from '../../../shared/macro/crossAssetMarkets.ts'
import { percentile } from '@savytskyi/charts/core/statistics'
import type { EnergyHistory } from '../../../shared/types/energy.ts'
import { direction, numericPoints, quarterlyChanges, regimes, recessionPeriods } from '../../../shared/macro/cycles.ts'
import { bankAssetCode, changed, fedProxyInputs, netLiquidity } from '../../../shared/macro/liquidity.ts'
import { policyCycles } from '../../../shared/macro/policy.ts'
import type { VintageArchive } from '../../../shared/macro/vintages.ts'

export const indicators = {
  DGS10: { label: 'Nominal 10-year Treasury yield', calculation: 'Monthly change', unit: 'pp' },
  DFII10: { label: 'Real 10-year Treasury yield', calculation: 'Monthly change', unit: 'pp' },
  DTWEXBGS: { label: 'Broad U.S. dollar index', calculation: 'Monthly growth', unit: '%' },
  WALCL: { label: 'Federal Reserve balance sheet', calculation: 'Monthly growth', unit: '%' },
  [bankAssetCode('XM', 'EUR')]: { label: 'Eurosystem balance sheet (BIS, local currency)', calculation: 'Monthly growth', unit: '%' },
  net: { label: 'U.S. net liquidity proxy', calculation: 'Monthly change', unit: 'billion USD' },
  M2SL: { label: 'U.S. M2 money supply', calculation: 'Year-over-year growth', unit: '%' },
  BAMLH0A0HYM2: { label: 'U.S. high-yield credit spread', calculation: 'Monthly change', unit: 'pp' },
  CPIAUCSL: { label: 'U.S. consumer price inflation', calculation: 'Year-over-year growth', unit: '%' },
  GDPC1: { label: 'U.S. real GDP growth', calculation: 'Year-over-year growth', unit: '%' },
  T10Y2Y: { label: 'U.S. 10-year minus 2-year yield curve', calculation: 'Monthly change', unit: 'pp' },
}

export const regimeFamilies = {
  growth: { label: 'Economic growth', options: ['Accelerating', 'Decelerating', 'Unchanged'] },
  inflation: { label: 'Inflation', options: ['Rising', 'Falling', 'Unchanged'] },
  cycle: { label: 'Growth and inflation regimes', options: [
    'Accelerating growth · rising inflation', 'Accelerating growth · falling inflation',
    'Decelerating growth · rising inflation', 'Decelerating growth · falling inflation', 'Unchanged growth or inflation',
  ] },
  policy: { label: 'Monetary policy', options: ['Tightening', 'Easing', 'Unchanged'] },
  liquidity: { label: 'U.S. net liquidity', options: ['Expanding', 'Contracting', 'Unchanged'] },
  conditions: { label: 'Financial conditions', options: ['Tightening', 'Loosening', 'Unchanged'] },
  recession: { label: 'U.S. business cycle', options: ['Recession', 'Recovery', 'Other expansion'] },
}
export type RegimeFamily = keyof typeof regimeFamilies
export const cycleFamily = (family: RegimeFamily) => ['growth', 'inflation', 'cycle'].includes(family)
export function regimeCodes(family: RegimeFamily) {
  switch (family) {
    case 'growth': return ['GDPC1']
    case 'inflation': return ['CPIAUCSL']
    case 'cycle': return ['GDPC1', 'CPIAUCSL']
    case 'policy': return ['DFEDTARU']
    case 'liquidity': return fedProxyInputs
    case 'conditions': return ['NFCI']
    case 'recession': return ['USREC']
  }
}
export const indicatorCodes = (indicator: string) => indicator === 'net' ? fedProxyInputs : [indicator]
export const vintageCode = (code: string) => code === 'GDPC1' || code === 'CPIAUCSL'

export type MarketPeriod = { period: number; start: string; end: string; daily: number[]; value: number }
export type Observation = { date: string; value: number; available?: string }
type Histories = Record<string, EnergyHistory | undefined>
type Archives = Record<string, VintageArchive | undefined>

export const month = (day: string) => Number(day.slice(0, 4)) * 12 + Number(day.slice(5, 7)) - 1
export const monthDate = (period: number) => `${Math.floor(period / 12)}-${String(period % 12 + 1).padStart(2, '0')}-01`
const lastDay = (period: number) => new Date(Date.parse(monthDate(period + 1)) - 86_400_000).toISOString().slice(0, 10)
const shiftDays = (day: string, days: number) => new Date(Date.parse(day) + days * 86_400_000).toISOString().slice(0, 10)
const bucket = (date: string, width: number) => Math.floor(month(date) / width) * width

export function marketPeriods(market: MarketReturns, width: number, from: string, to: string) {
  const groups = new Map<number, { start: string; end: string; daily: number[]; complete: boolean; months: Set<number> }>()
  let previous = ''
  for (const [date, value] of market.points) {
    const period = bucket(date, width)
    const group = groups.get(period) ?? { start: previous, end: date, daily: [], complete: true, months: new Set<number>() }
    group.end = date
    group.months.add(month(date))
    if (value == null || !Number.isFinite(value)) group.complete = false
    else group.daily.push(value)
    groups.set(period, group)
    previous = date
  }
  return [...groups].flatMap(([period, { start, end, daily, complete, months }]): MarketPeriod[] => {
    const final = lastDay(period + width - 1)
    if (!complete || months.size !== width || !start || month(start) !== period - 1 ||
        monthDate(period) < from || final > to || final > market.through) return []
    return [{ period, start, end, daily, value: 100 * (daily.reduce((total, r) => total * (1 + r), 1) - 1) }]
  })
}

function proxy(histories: Histories) {
  return netLiquidity(histories.WALCL, histories.WDTGAL, histories.RRPONTSYD)
}

function latestByMonth(history?: EnergyHistory | null) {
  const values = new Map<number, Observation>()
  for (const point of numericPoints(history?.points ?? [])) {
    const period = month(point.date)
    const tolerance = history?.meta.frequency === 'daily' ? 7 : history?.meta.frequency === 'weekly' ? 14 : null
    if (tolerance != null && point.date < shiftDays(lastDay(period), -tolerance)) continue
    const prior = values.get(period)
    if (!prior || point.date > prior.date) values.set(period, point)
  }
  return values
}

function monthlyChange(history: EnergyHistory | null | undefined, relative = false) {
  const levels = latestByMonth(history)
  return new Map([...levels].flatMap(([period, point]): Array<[number, Observation]> => {
    const prior = levels.get(period - 1)
    if (!prior || (relative && prior.value <= 0)) return []
    return [[period, { date: point.date, value: relative ? 100 * (point.value / prior.value - 1) : point.value - prior.value }]]
  }))
}

function vintagePoints(archive: VintageArchive | undefined): Array<Observation & { available: string }> {
  return (archive?.points ?? []).flatMap(point => point.value != null &&
    Number.isFinite(point.value) && point.available
    ? [{ date: point.date, value: point.value, available: point.available }] : [])
}

export function macroObservations(code: string, histories: Histories, archives: Archives, vintage: boolean) {
  const history = histories[code]
  const width = code === 'GDPC1' ? 3 : 1
  if (vintage && vintageCode(code)) {
    const result = new Map<number, Observation[]>()
    // Keep newest reference periods first so matching can take the first eligible release.
    const points = vintagePoints(archives[code]).sort((a, b) =>
      b.date.localeCompare(a.date) || b.available.localeCompare(a.available))
    for (const point of points) {
      const period = bucket(point.available, width)
      const group = result.get(period)
      if (group) group.push(point)
      else result.set(period, [point])
    }
    return result
  }
  const points = history && (vintageCode(code) || code === 'M2SL')
    ? latestByMonth(changed(history, width === 3 ? 4 : 12, true))
    : monthlyChange(code === 'net' ? proxy(histories) : history,
      code === 'DTWEXBGS' || code === 'WALCL' || code.startsWith('WS_CBTA.'))
  return new Map([...points].map(([period, point]) => [period, [point]]))
}

const signIndex = (x: number) => x > 0 ? 0 : x < 0 ? 1 : 2

function cycleIndex(growthChange: number, inflationChange: number) {
  const growth = direction(growthChange)
  const inflation = direction(inflationChange)
  if (growth === 'unchanged' || inflation === 'unchanged') return 4
  return (growth === 'accelerating' ? 0 : 2) + (inflation === 'accelerating' ? 0 : 1)
}

export function classify(family: RegimeFamily, periods: MarketPeriod[], histories: Histories, archives: Archives, vintage: boolean) {
  if (family === 'growth' || family === 'inflation' || family === 'cycle') {
    const gdp = vintagePoints(archives.GDPC1)
    const cpi = vintagePoints(archives.CPIAUCSL)
    const growth = vintage ? gdp : histories.GDPC1?.points ?? []
    const inflation = vintage ? cpi : histories.CPIAUCSL?.points ?? []
    const rows = family === 'cycle'
      ? regimes(growth, inflation, vintage).map(row => ({ date: row.date, index: cycleIndex(row.growthChange, row.inflationChange) }))
      : quarterlyChanges(family === 'growth' ? growth : inflation, vintage, family)
        .map(row => ({ date: row.date, index: signIndex(row.change) }))
    const gdpDates = new Map(gdp.map(point => [month(point.date), point.available]))
    const cpiDates = new Map(cpi.map(point => [month(point.date), point.available]))
    const ready = rows.map(row => {
      const q = month(row.date)
      const quarters = [q, q - 3]
      const dates = quarters.flatMap(start => [
        ...(family === 'inflation' ? [] : [gdpDates.get(start)]),
        ...(family === 'growth' ? [] : [cpiDates.get(start), cpiDates.get(start + 1), cpiDates.get(start + 2)]),
      ])
      const available = dates.every(day => day != null) ? dates.sort().at(-1) : undefined
      return { ...row, available }
    }).reverse()
    return periods.map(period => {
      const q = bucket(monthDate(period.period), 3)
      const row = vintage ? ready.find(item => item.available && item.available < period.start &&
        month(item.date) + 6 >= period.period) : ready.find(item => month(item.date) === q)
      return row?.index ?? null
    })
  }
  if (family === 'recession') {
    const points = histories.USREC?.points ?? []
    const byMonth = latestByMonth(histories.USREC)
    const recoveries = recessionPeriods(points).map(row => month(row.end)).filter(end => byMonth.get(end)?.value === 0)
    return periods.map(({ period }) => {
      const flag = byMonth.get(period)?.value
      if (flag === 1) return 0
      if (flag !== 0) return null
      return recoveries.some(start => start <= period && period < start + 12) ? 1 : 2
    })
  }
  if (family === 'policy') {
    const levels = latestByMonth(histories.DFEDTARU)
    const cycles = policyCycles([...levels].sort(([a], [b]) => a - b).map(([period, point]) =>
      ({ date: monthDate(period), value: point.value })), 32)
    return periods.map(({ period }) => {
      if (!levels.has(period) || !levels.has(period - 1)) return null
      const date = monthDate(period)
      const cycle = cycles.find(item => date >= item.start && date <= item.end)
      return cycle ? cycle.direction === 'Tightening' ? 0 : 1 : 2
    })
  }
  const changes = monthlyChange(family === 'liquidity' ? proxy(histories) : histories.NFCI)
  return periods.map(({ period }) => {
    const point = changes.get(period)
    return point ? signIndex(point.value) : null
  })
}

export const coverage = (periods: MarketPeriod[]) => periods.length ? `${periods[0].start} to ${periods.at(-1)!.end}` : 'None'

export function summary(periods: MarketPeriod[]) {
  const values = periods.map(row => row.value)
  const n = values.length
  const mean = n ? values.reduce((total, value) => total + value, 0) / n : null
  let level = 1, peak = 1, drawdown = 0, prior: number | undefined
  for (const row of periods) {
    if (prior !== row.period - 1) {
      level = 1
      peak = 1
    }
    for (const value of row.daily) {
      level *= 1 + value
      peak = Math.max(peak, level)
      drawdown = Math.min(drawdown, level / peak - 1)
    }
    prior = row.period
  }
  return { n, mean, median: percentile(values, 50),
    volatility: n > 1 && mean != null ? Math.sqrt(values.reduce((sum, value) => sum + (value - mean) ** 2, 0) / (n - 1)) : null,
    positive: n ? 100 * values.filter(value => value > 0).length / n : null,
    drawdown: n ? 100 * drawdown : null }
}

export function match(periods: MarketPeriod[], observations: Map<number, Observation[]>, lag: number, width: number) {
  return periods.flatMap(row => {
    const point = observations.get(row.period - lag * width)
      ?.find(point => !point.available || point.available < row.start)
    return point ? [{ row, point, x: point.value, y: row.value }] : []
  })
}

export const minCorrelation = 6
export const smallSample = 20

export function correlation(pairs: readonly { x: number; y: number }[]) {
  if (pairs.length < minCorrelation) return null
  const mx = pairs.reduce((sum, point) => sum + point.x, 0) / pairs.length
  const my = pairs.reduce((sum, point) => sum + point.y, 0) / pairs.length
  let xx = 0, yy = 0, xy = 0
  for (const pair of pairs) {
    const x = pair.x - mx, y = pair.y - my
    xx += x * x
    yy += y * y
    xy += x * y
  }
  return xx > 0 && yy > 0 ? Math.max(-1, Math.min(1, xy / Math.sqrt(xx * yy))) : null
}

export function rollingCorrelation(pairs: ReturnType<typeof match>, width: number, window: number) {
  const byPeriod = new Map(pairs.map(pair => [pair.row.period, pair]))
  return pairs.map(pair => {
    const sample = Array.from({ length: window }, (_, index) => byPeriod.get(pair.row.period - index * width))
    return { period: pair.row.period, value: sample.every(entry => entry != null) ? correlation(sample) : null }
  })
}
