import type { EnergyHistory, EnergyPoint } from '../types/energy.ts'

export const cliCodes: Record<string, string> = {
  US: 'USALOLITOAASTSAM', DE: 'DEULOLITOAASTSAM', GB: 'GBRLOLITOAASTSAM', JP: 'JPNLOLITOAASTSAM',
}

export const usCycleIndicators = [
  { code: cliCodes.US, timing: 'Leading' },
  { code: 'GACDISA066MSFRBNY', timing: 'Coincident' },
  { code: 'AMTMNO', timing: 'Leading' },
  { code: 'ICSA', timing: 'Leading' },
  { code: 'PERMIT', timing: 'Leading' },
  { code: 'HOUST', timing: 'Leading' },
  { code: 'GAFDFSA066MSFRBPHI', timing: 'Leading' },
  { code: 'T10Y3M', timing: 'Leading' },
  { code: 'T10Y2Y', timing: 'Leading' },
  { code: 'CPFFM', timing: 'Leading' },
  { code: 'INDPRO', timing: 'Coincident' },
  { code: 'IPMAN', timing: 'Coincident' },
  { code: 'REV000000APSA', timing: 'Coincident' },
  { code: 'PAYEMS', timing: 'Coincident' },
  { code: 'CFNAIMA3', timing: 'Coincident' },
  { code: 'RECPROUSM156N', timing: 'Coincident' },
  { code: 'BUSINV', timing: 'Lagging' },
  { code: 'UNRATE', timing: 'Lagging' },
  { code: 'SAHMREALTIME', timing: 'Lagging' },
] as const

export const cycleFredCodes = [...new Set([
  ...Object.values(cliCodes), ...usCycleIndicators.map(item => item.code), 'USREC',
])]

export const nberUrl = 'https://www.nber.org/research/data/us-business-cycle-expansions-and-contractions'

function month(date: string) {
  return Number(date.slice(0, 4)) * 12 + Number(date.slice(5, 7)) - 1
}

function monthStart(period: number) {
  return `${Math.floor(period / 12)}-${String(period % 12 + 1).padStart(2, '0')}-01`
}

export function quarterStart(date: string) {
  return monthStart(Math.floor(month(date) / 3) * 3)
}

export function nextQuarter(date: string) {
  return monthStart(month(quarterStart(date)) + 3)
}

export function numericPoints(points: EnergyPoint[]) {
  return points.filter((point): point is { date: string; value: number } =>
    point.value != null && Number.isFinite(point.value))
}

export function quarterlyChanges(points: EnergyPoint[], publishedRates: boolean, series: 'growth' | 'inflation') {
  const values = new Map(numericPoints(points).map(point => [month(point.date), point.value]))
  const annual = (period: number) => {
    const current = values.get(period)
    if (publishedRates || current == null) return current
    const base = values.get(period - 12)
    return base != null && base > 0 ? 100 * (current / base - 1) : undefined
  }
  const quarter = (period: number) => {
    const a = annual(period)
    if (series === 'growth') return a
    const b = annual(period + 1)
    const c = annual(period + 2)
    return a != null && b != null && c != null ? (a + b + c) / 3 : undefined
  }
  return [...values.keys()].sort((a, b) => a - b).flatMap(period => {
    if (period % 3 !== 0) return []
    const current = quarter(period)
    const previous = quarter(period - 3)
    return current != null && previous != null
      ? [{ date: monthStart(period), value: current, change: current - previous }] : []
  })
}

export function regimes(gdp: EnergyPoint[], prices: EnergyPoint[], publishedRates: boolean) {
  const inflation = new Map(quarterlyChanges(prices, publishedRates, 'inflation').map(row => [row.date, row]))
  return quarterlyChanges(gdp, publishedRates, 'growth').flatMap(growth => {
    const price = inflation.get(growth.date)
    return price ? [{ date: growth.date, growth: growth.value, inflation: price.value,
      growthChange: growth.change, inflationChange: price.change }] : []
  })
}

export function direction(change: number) {
  return change > 0 ? 'accelerating' : change < 0 ? 'decelerating' : 'unchanged'
}

export function recessionPeriods(points: EnergyPoint[]) {
  const periods: { start: string; end: string }[] = []
  for (const point of points) {
    if (point.value !== 1) continue
    const date = month(point.date)
    const last = periods.at(-1)
    const end = monthStart(date + 1)
    if (last?.end === monthStart(date)) last.end = end
    else periods.push({ start: monthStart(date), end })
  }
  return periods
}

// Rank each value against the numeric observations in the selected history.
export function percentileRanks(points: EnergyPoint[]) {
  const sorted = numericPoints(points).map(point => point.value).sort((a, b) => a - b)
  const ranks = new Map<number, number>()
  for (let first = 0; first < sorted.length;) {
    let end = first + 1
    while (sorted[end] === sorted[first]) end++
    ranks.set(sorted[first], 100 * (first + end) / (2 * sorted.length))
    first = end
  }
  return ranks
}

export function percentileHistory(history: EnergyHistory): EnergyHistory {
  const ranks = percentileRanks(history.points)
  return { ...history, meta: { ...history.meta, unit: '%' },
    points: history.points.map(point => ({ ...point, value: point.value == null ? null : ranks.get(point.value) ?? null })) }
}
