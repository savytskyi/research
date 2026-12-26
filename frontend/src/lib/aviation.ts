import type { EnergyHistory, EnergyPoint, EnergySeries, EnergyFrequency } from '../../shared/types/energy.ts'
import { availableRanges, nextPeriod } from './energy.ts'

export const aviationRangesFor = (frequency: EnergyFrequency) => availableRanges([], frequency)
export const isAviation = (s: EnergySeries) => s.metric === 'flights' && s.product === 'aviation'
export const fuelCandidates = (series: EnergySeries[], country: string) => series.filter(s =>
  s.country === country && s.product === 'jet_kerosene' && ['consumption', 'product_supplied'].includes(s.metric)
  && ['monthly', 'annual'].includes(s.frequency)).sort((a, b) => Number(b.source === 'JODI') - Number(a.source === 'JODI') || a.title.localeCompare(b.title))

const day = 86400000
const dateString = (value: number) => new Date(value).toISOString().slice(0, 10)
function yearDate(date: string, year: number) {
  const candidate = `${year}${date.slice(4)}`
  return dateString(Date.parse(candidate)) === candidate ? candidate : '' // Feb 29 has no non-leap counterpart.
}
function baseline2019Date(value: string, frequency: EnergyFrequency) {
  if (frequency !== 'weekly') return yearDate(value, 2019)
  const current = new Date(value)
  const weekday = current.getUTCDay() || 7
  current.setUTCDate(current.getUTCDate() + 4 - weekday)
  const week = Math.ceil(((current.getTime() - Date.UTC(current.getUTCFullYear(), 0, 1)) / day + 1) / 7)
  const jan4 = new Date(Date.UTC(2019, 0, 4))
  jan4.setUTCDate(4 - (jan4.getUTCDay() || 7) + 1 + (week - 1) * 7 + weekday - 1)
  // 2019 has 52 ISO weeks; no substitute for week 53.
  return week <= 52 ? dateString(jan4.getTime()) : ''
}
const pct = (current: number | null, base: number | null | undefined) => current != null && base != null && base > 0 ? (current / base - 1) * 100 : null

function average(values: Map<string, number | null>, date: string, days: number) {
  let sum = 0
  for (let i = 0; i < days; i++) {
    const value = values.get(dateString(Date.parse(date) - i * day))
    if (value == null) return null
    sum += value
  }
  return sum / days
}

/** Exact calendar windows; no rolling over the last N available records. */
export function aviationData(history: EnergyHistory) {
  if (history.aviation_indicators) return history.aviation_indicators.points.map(p => ({ ...p, baseline2019: null }))
  const { points, meta } = history
  const values = new Map(points.map(p => [p.date, p.value]))
  return points.map(p => {
    const year = Number(p.date.slice(0, 4))
    const seasonal = Array.from(
      { length: 5 },
      (_, i) => values.get(meta.frequency === 'weekly' ? dateString(Date.parse(p.date) - 364 * (i + 1) * day) : yearDate(
        p.date,
        year - i - 1
      ))
    )
    const normal = meta.frequency !== 'annual' && seasonal.every(v => v != null) ? seasonal.reduce<number>((sum, v) => sum + v!, 0) / 5 : null
    const baseline = values.get(baseline2019Date(p.date, meta.frequency)) ?? null
    const previous = meta.frequency === 'monthly' ? new Date(Date.UTC(
      year,
      Number(p.date.slice(
        5,
        7
      ))-2,
      1
    )).toISOString().slice(
      0,
      10
    ) : meta.frequency === 'annual' ? yearDate(
      p.date,
      year-1
    ) : dateString(Date.parse(p.date)-(meta.frequency === 'weekly' ? 7 : 1)*day)
    return { date: p.date, value: p.value,
      change: pct(p.value,values.get(previous)),
      weekly_change: meta.frequency === 'daily' ? pct(average(values,p.date,7),average(values,dateString(Date.parse(p.date)-7*day),7)) : null,
      average7: meta.frequency === 'daily' ? average(values, p.date, 7) : null,
      average30: meta.frequency === 'daily' ? average(values, p.date, 30) : null,
      normal: meta.frequency === 'annual' ? null : normal,
      baseline2019: baseline, versus2019: year > 2019 ? pct(p.value, baseline) : null,
      versus_normal: pct(p.value, normal),
      yoy: pct(p.value, values.get(meta.frequency === 'weekly' ? dateString(Date.parse(p.date) - 364 * day) : yearDate(p.date, year - 1))) }
  })
}

/** Missing calendar periods break every plotted line, including rolling averages. */
export function aviationChartRows(rows: ReturnType<typeof aviationData>, frequency: EnergySeries['frequency']) {
  return rows.flatMap((row, index) => {
    const expected = index ? nextPeriod(rows[index - 1].date, frequency) : row.date
    const empty = {
      date: expected,
      value: null,
      average7: null,
      average30: null,
      normal: null,
      baseline2019: null,
      versus2019: null,
      versus_normal: null,
      yoy: null
    }
    return expected < row.date ? [empty, row] : [row]
  })
}

function dailyToMonthly(points: EnergyPoint[]): EnergyPoint[] {
  const values = new Map(points.map(p => [p.date, p.value]))
  const months = [...new Set(points.map(p => p.date.slice(0, 7)))].sort()
  return months.map(month => {
    const [year, m] = month.split('-').map(Number)
    const n = new Date(Date.UTC(year, m, 0)).getUTCDate()
    let sum = 0, complete = true
    for (let d = 1; d <= n; d++) {
      const value = values.get(`${month}-${String(d).padStart(2, '0')}`)
      if (value == null) complete = false
      else sum += value
    }
    return { date: `${month}-01`, value: complete ? sum : null }
  })
}

function monthlyFuelToAnnual(history: EnergyHistory): EnergyPoint[] {
  const rates = ['kb/d', 'bbl/day', 'mb/d'].includes(history.meta.unit)
  const quantities = ['kt', 'tonnes', 'kb', 'bbl', 'mb'].includes(history.meta.unit)
  if (!rates && !quantities) return []
  const values = new Map(history.points.map(p => [p.date, p.value]))
  const years = [...new Set(history.points.map(p => Number(p.date.slice(0, 4))))].sort()
  return years.map(year => {
    let sum = 0, days = 0, complete = true
    for (let month = 1; month <= 12; month++) {
      const value = values.get(`${year}-${String(month).padStart(2, '0')}-01`)
      const n = new Date(Date.UTC(year, month, 0)).getUTCDate()
      days += n
      if (value == null) complete = false
      else sum += value * (rates ? n : 1)
    }
    return { date: `${year}-01-01`, value: complete ? sum / (rates ? days : 1) : null }
  })
}

export function aviationComparison(activity: EnergyHistory, fuel: EnergyHistory) {
  const frequency: EnergyFrequency = activity.meta.frequency === 'annual' ? 'annual' : 'monthly'
  if (activity.meta.facility || activity.meta.frequency === 'weekly' || !activity.meta.country || activity.meta.country !== fuel.meta.country || !isAviation(activity.meta)
      || !fuelCandidates([fuel.meta], activity.meta.country).length) return { points: [], frequency, base: null }
  const a = activity.meta.frequency === 'daily' ? dailyToMonthly(activity.points) : activity.points
  const b = frequency === 'annual' && fuel.meta.frequency === 'monthly' ? monthlyFuelToAnnual(fuel)
    : frequency === fuel.meta.frequency ? fuel.points : []
  const av = new Map(a.map(p => [p.date, p.value])), bv = new Map(b.map(p => [p.date, p.value]))
  const dates = [...new Set([...av.keys(), ...bv.keys()])].sort()
  if (!dates.length || !b.length) return { points: [], frequency, base: null }
  const points = []
  for (let date = dates[0]; date <= dates.at(-1)!; date = nextPeriod(date, frequency)) {
    points.push({ date, activity: av.get(date) ?? null, fuel: bv.get(date) ?? null })
  }
  const base = points.find(p => p.activity != null && p.activity > 0 && p.fuel != null && p.fuel > 0) ?? null
  return { frequency, base: base?.date ?? null, points: points.map(p => ({ ...p,
    activityIndex: base && p.activity != null ? p.activity / base.activity! * 100 : null,
    fuelIndex: base && p.fuel != null ? p.fuel / base.fuel! * 100 : null })) }
}
