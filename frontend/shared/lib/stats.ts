import {
  differenceInCalendarDays,
  endOfMonth,
  getISOWeek,
  getISOWeekYear,
  parseISO,
  subMonths,
  subYears
} from 'date-fns'
import type { Frequency, TimePoint } from '../types/data'

export type RangeKey = '3M' | '6M' | '1Y' | '3Y' | '5Y' | '10Y' | 'All'

export function validValues(points: TimePoint[], key = 'value') {
  return points
    .map((point) => typeof point[key] === 'number' ? point[key] as number : null)
    .filter((value): value is number => value != null && Number.isFinite(value))
}

export function latestValid<T extends TimePoint>(points: T[], key = 'value') {
  for (let index = points.length - 1; index >= 0; index -= 1) {
    if (typeof points[index][key] === 'number') return { point: points[index], index }
  }
  return null
}

export function previousValid<T extends TimePoint>(points: T[], startIndex: number, key = 'value') {
  for (let index = startIndex - 1; index >= 0; index -= 1) {
    if (typeof points[index][key] === 'number') return { point: points[index], index }
  }
  return null
}

export function percentile(value: number | null, history: number[]) {
  if (value == null || !history.length) return null
  return history.filter((item) => item < value).length / history.length * 100
}

// Empirical percentile used by COT level charts and Risk Intelligence.
export function midpointPercentile(value: number | null, history: number[]) {
  if (value == null || !Number.isFinite(value)) return null
  let count = 0
  let rank = 0
  for (const item of history) {
    if (!Number.isFinite(item)) continue
    count += 1
    if (item < value) rank += 1
    else if (item === value) rank += 0.5
  }
  return count ? 100 * rank / count : null
}

export function mean(values: number[]) {
  return values.length ? values.reduce((sum, value) => sum + value, 0) / values.length : null
}

export function zScore(value: number | null, history: number[]) {
  if (value == null || !Number.isFinite(value) || history.length < 2) return null
  const origin = history[0]
  const average = history.reduce((sum, item) => sum + (item - origin), 0) / history.length
  const variance = history.reduce((sum, item) => sum + (item - origin - average) ** 2, 0) / (history.length - 1)
  const deviation = Math.sqrt(variance)
  const result = (value - origin - average) / deviation
  return Number.isFinite(result) ? result : null
}

export function filterRange<T extends TimePoint>(points: T[], range: RangeKey) {
  if (range === 'All' || !points.length) return points
  const latest = parseISO(points.at(-1)!.date)
  const starts: Record<Exclude<RangeKey, 'All'>, Date> = {
    '3M': subMonths(latest, 3),
    '6M': subMonths(latest, 6),
    '1Y': subYears(latest, 1),
    '3Y': subYears(latest, 3),
    '5Y': subYears(latest, 5),
    '10Y': subYears(latest, 10)
  }
  return points.filter((point) => parseISO(point.date) >= starts[range])
}

export function valuesSince(points: TimePoint[], years: number, key = 'value') {
  const latest = latestValid(points, key)
  if (!latest) return []
  const start = subYears(parseISO(latest.point.date), years)
  return points
    .filter((point) => parseISO(point.date) >= start && typeof point[key] === 'number')
    .map((point) => point[key] as number)
}

export function transformSeries(
  points: TimePoint[],
  mode: 'level' | 'change' | 'average4' | 'average12' | 'average13' | 'average52' | 'yoy' | 'percentile' | 'zscore',
  frequency: Frequency,
  sourceKey = 'value'
) {
  const period = frequency === 'daily' ? 252 : frequency === 'weekly' ? 52 : 12
  const numeric = points.map((point) => typeof point[sourceKey] === 'number' ? point[sourceKey] as number : null)
  const output = points.map((point, index) => {
    const value = numeric[index]
    let transformed: number | null = value
    if (mode === 'change') {
      const previous = index ? numeric[index - 1] : null
      transformed = value != null && previous != null ? value - previous : null
    } else if (mode === 'yoy') {
      const previous = index >= period ? numeric[index - period] : null
      transformed = value != null && previous != null ? value - previous : null
    } else if (mode.startsWith('average')) {
      const window = Number(mode.replace('average', ''))
      const sample = numeric.slice(Math.max(0, index - window + 1), index + 1)
        .filter((item): item is number => item != null)
      transformed = sample.length === window ? mean(sample) : null
    } else if (mode === 'percentile') {
      const sample = numeric.slice(Math.max(0, index - period * 5 + 1), index + 1)
        .filter((item): item is number => item != null)
      transformed = sample.length >= period ? percentile(value, sample) : null
    } else if (mode === 'zscore') {
      const sample = numeric.slice(Math.max(0, index - period * 5 + 1), index + 1)
        .filter((item): item is number => item != null)
      transformed = sample.length >= period ? zScore(value, sample) : null
    }
    return { ...point, value: transformed }
  })
  return output
}

// Calendar-based horizons for daily series. Row offsets are wrong for daily files:
// FRED rows include weekday holidays (null values), so 252 rows is not one year.
// The anchor is the last valid observation on or before `date - months`, and must be
// within `maxGapDays` of that target so a data gap cannot silently stretch the horizon.
export function calendarReturns<T extends TimePoint>(points: T[], months: number, maxGapDays = 7) {
  const valid = points.filter((point) => typeof point.value === 'number' && Number.isFinite(point.value))
  let anchor = -1
  return points.map((point) => {
    const value = typeof point.value === 'number' ? point.value : null
    const target = subMonths(parseISO(point.date), months)
    while (anchor + 1 < valid.length && parseISO(valid[anchor + 1].date) <= target) anchor += 1
    const base = anchor >= 0 ? valid[anchor] : null
    const usable = base != null && differenceInCalendarDays(target, parseISO(base.date)) <= maxGapDays
    const previous = usable ? base.value as number : null
    return { ...point, value: value != null && previous ? (value / previous - 1) * 100 : null }
  })
}

// Percentile of each value within the trailing `years` calendar years of valid values;
// null until at least `minYears` of history exists.
export function calendarPercentiles<T extends TimePoint>(points: T[], years: number, minYears = 1) {
  const valid = points.filter((point) => typeof point.value === 'number' && Number.isFinite(point.value))
  const firstDate = valid.length ? parseISO(valid[0].date) : null
  let start = 0
  let end = 0
  return points.map((point) => {
    const value = typeof point.value === 'number' ? point.value : null
    const date = parseISO(point.date)
    while (end < valid.length && parseISO(valid[end].date) <= date) end += 1
    const windowStart = subYears(date, years)
    while (start < end && parseISO(valid[start].date) < windowStart) start += 1
    const enough = firstDate != null && firstDate <= subYears(date, minYears)
    const history = valid.slice(start, end).map((item) => item.value as number)
    return { ...point, value: value != null && enough ? percentile(value, history) : null }
  })
}

export function periodChange(points: TimePoint[], periods: number, key = 'value') {
  const latest = latestValid(points, key)
  if (!latest) return null
  let remaining = periods
  for (let index = latest.index - 1; index >= 0; index -= 1) {
    if (typeof points[index][key] !== 'number') continue
    remaining -= 1
    if (!remaining) return (latest.point[key] as number) - (points[index][key] as number)
  }
  return null
}

export function currentStats(points: TimePoint[], key = 'value') {
  const latest = latestValid(points, key)
  if (!latest) return null
  const previous = previousValid(points, latest.index, key)
  const value = latest.point[key] as number
  const previousValue = previous?.point[key] as number | undefined
  const change = previousValue == null ? null : value - previousValue
  return {
    value,
    date: latest.point.date,
    change,
    percentChange: change != null && previousValue ? change / Math.abs(previousValue) * 100 : null,
    change4: periodChange(points, 4, key),
    percentile1y: percentile(value, valuesSince(points, 1, key)),
    percentile3y: percentile(value, valuesSince(points, 3, key)),
    percentile5y: percentile(value, valuesSince(points, 5, key)),
    percentileAll: percentile(value, validValues(points, key)),
    zscore: zScore(value, valuesSince(points, 5, key))
  }
}

export type SeasonalPoint = TimePoint & {
  current: number | null
  previous: number | null
  average: number | null
  band: [number, number] | null
}

export function weeklySeasonality(points: TimePoint[]): SeasonalPoint[] {
  const latest = latestValid(points)
  if (!latest) return []
  const currentYear = getISOWeekYear(parseISO(latest.point.date))
  const byYearWeek = new Map<string, number>()
  for (const point of points) {
    if (typeof point.value !== 'number') continue
    const date = parseISO(point.date)
    byYearWeek.set(`${getISOWeekYear(date)}-${getISOWeek(date)}`, point.value)
  }
  const historyYears = [1, 2, 3, 4, 5].map((offset) => currentYear - offset)
  return Array.from({ length: 53 }, (_, offset) => {
    const week = offset + 1
    const history = historyYears
      .map((year) => byYearWeek.get(`${year}-${week}`))
      .filter((value): value is number => value != null)
    const low = history.length ? Math.min(...history) : null
    const high = history.length ? Math.max(...history) : null
    return {
      date: `W${String(week).padStart(2, '0')}`,
      value: byYearWeek.get(`${currentYear}-${week}`) ?? null,
      current: byYearWeek.get(`${currentYear}-${week}`) ?? null,
      previous: byYearWeek.get(`${currentYear - 1}-${week}`) ?? null,
      average: mean(history),
      band: low != null && high != null ? [low, high] : null
    }
  })
}

export function latestSeasonalDeviation(points: TimePoint[]) {
  const latest = latestValid(points)
  if (!latest) return null
  const latestDate = parseISO(latest.point.date)
  const currentYear = getISOWeekYear(latestDate)
  const week = getISOWeek(latestDate)
  const history = points.filter((point) => {
    const date = parseISO(point.date)
    const year = getISOWeekYear(date)
    return typeof point.value === 'number' && getISOWeek(date) === week && year >= currentYear - 5 && year < currentYear
  }).map((point) => point.value as number)
  const average = mean(history)
  return average == null ? null : (latest.point.value as number) - average
}

export function ageInDays(date: string, frequency: Frequency) {
  const observation = frequency === 'monthly' ? endOfMonth(parseISO(date)) : parseISO(date)
  return differenceInCalendarDays(new Date(), observation)
}
