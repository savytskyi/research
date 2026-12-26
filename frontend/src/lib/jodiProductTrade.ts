import type { ProductTradePoint } from '../../shared/types/jodiProductTrade'

export type TradeMetric = 'imports' | 'exports' | 'net'
export const TRADE_METRICS: TradeMetric[] = ['imports', 'exports', 'net']

export type DerivedTradePoint = ProductTradePoint & {
  [K in `${TradeMetric}Avg3` | `${TradeMetric}Yoy` | `${TradeMetric}YoyPct`]: number | null
}

const MONTH_LABELS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

function periodIndex(period: string) {
  const [year, month] = period.split('-').map(Number)
  return year * 12 + month - 1
}

/**
 * Adds a trailing 3-month average and the change on the same month a year earlier for
 * imports, exports and net. The average needs all three months reported; YoY needs both
 * months. Months are matched by calendar period, so a gap in the input never shifts the base.
 */
export function deriveTrade(points: ProductTradePoint[]): DerivedTradePoint[] {
  const byIndex = new Map(points.map((point) => [periodIndex(point.period), point]))
  return points.map((point) => {
    const index = periodIndex(point.period)
    const derived = { ...point } as DerivedTradePoint
    for (const metric of TRADE_METRICS) {
      const window = [index - 2, index - 1, index].map((at) => byIndex.get(at)?.[metric] ?? null)
      derived[`${metric}Avg3`] = window.every((value) => value != null) ? (window as number[]).reduce((sum, value) => sum + value, 0) / 3 : null
      const current = point[metric]
      const base = byIndex.get(index - 12)?.[metric] ?? null
      derived[`${metric}Yoy`] = current != null && base != null ? current - base : null
      // A percentage is meaningless for a signed net position or a zero base.
      derived[`${metric}YoyPct`] = metric !== 'net' && current != null && base != null && base > 0 ? (current - base) / base * 100 : null
    }
    return derived
  })
}

/** The latest point with a reported value for `metric`. */
export function latestReported<T extends ProductTradePoint>(points: T[], metric: TradeMetric = 'imports') {
  for (let index = points.length - 1; index >= 0; index -= 1) if (points[index][metric] != null) return points[index]
  return null
}

export type SeasonalTradeRow = {
  date: string
  current: number | null
  previous: number | null
  average: number | null
  minimum: number | null
  maximum: number | null
}

/**
 * Jan–Dec rows comparing `year` and the year before with the five years before `year`.
 * The five-year average, minimum and maximum need all five years reported for that month.
 */
export function seasonalTrade(points: ProductTradePoint[], metric: TradeMetric, year: number): SeasonalTradeRow[] {
  const lookup = new Map(points.map((point) => [point.period, point[metric]]))
  const value = (y: number, month: number) => lookup.get(`${y}-${String(month).padStart(2, '0')}`) ?? null
  return MONTH_LABELS.map((label, i) => {
    const history = Array.from({ length: 5 }, (_, k) => value(year - 5 + k, i + 1))
    const complete = history.every((item) => item != null) ? history as number[] : null
    return {
      date: label,
      current: value(year, i + 1),
      previous: value(year - 1, i + 1),
      average: complete ? complete.reduce((sum, item) => sum + item, 0) / 5 : null,
      minimum: complete ? Math.min(...complete) : null,
      maximum: complete ? Math.max(...complete) : null
    }
  })
}

/** Latest reported month against the prior five-year range for the same calendar month. */
export function seasonalPosition(points: ProductTradePoint[], metric: TradeMetric) {
  const latest = latestReported(points, metric)
  if (!latest) return null
  const year = Number(latest.period.slice(0, 4))
  const row = seasonalTrade(points, metric, year)[Number(latest.period.slice(5, 7)) - 1]
  return {
    period: latest.period,
    value: latest[metric]!,
    average: row.average,
    minimum: row.minimum,
    maximum: row.maximum,
    deviation: row.average == null ? null : latest[metric]! - row.average
  }
}

export const ASSESSMENT_LABELS: Record<number, string> = {
  1: 'Comparable with other sources',
  2: 'Consult metadata',
  3: 'Not assessed'
}
