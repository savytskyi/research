import type { TimePoint } from '../../shared/types/data.ts'

export function shiftMonths(date: string, months: number) {
  const d = new Date(`${date.slice(0, 10)}T00:00:00Z`)
  const day = d.getUTCDate()
  d.setUTCDate(1)
  d.setUTCMonth(d.getUTCMonth() + months)
  d.setUTCDate(Math.min(day, new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + 1, 0)).getUTCDate()))
  return d.toISOString().slice(0, 10)
}

const dayMs = 86400000

// Actual weekly report dates may move around holidays. Break only longer gaps.
export function rigChartPoints(points: Array<{ date: string; value: number | null }>) {
  return points.flatMap((point, index) => {
    const previous = points[index - 1]
    return previous && Date.parse(point.date) - Date.parse(previous.date) > 10 * dayMs
      ? [{ date: new Date(Date.parse(previous.date) + 7 * dayMs).toISOString().slice(0, 10), value: null }, point]
      : [point]
  })
}

// WoW means consecutive reports, including holiday-shifted weeks.
export function rigChange(points: TimePoint[], months: number | 'week') {
  const last = points.at(-1)
  if (last?.value == null) return null
  if (months === 'week') {
    const prior = points.at(-2)
    const days = prior ? (Date.parse(last.date) - Date.parse(prior.date)) / dayMs : 0
    return prior?.value != null && days >= 4 && days <= 10 ? last.value - prior.value : null
  }
  const target = shiftMonths(last.date, -months)
  const prior = points.filter(p => p.date <= target && p.value != null).at(-1)
  return prior && Date.parse(target) - Date.parse(prior.date) <= 9 * dayMs ? last.value - prior.value! : null
}

export function monthly(points: TimePoint[]) {
  const groups = new Map<string, number[]>()
  for (const p of points) if (typeof p.value === 'number' && Number.isFinite(p.value)) {
    const key = p.date.slice(0, 7) + '-01'
    groups.set(key, [...(groups.get(key) || []), p.value])
  }
  return new Map([...groups].map(([date, values]) => [date, values.reduce((a, b) => a + b, 0) / values.length]))
}

export type ReportingMonth = {
  date: string; value: number | null; status: 'complete' | 'partial'; reported: number; expected: number
  reportingDates: string[]; ambiguousSlots: string[]; reportingSlots: string[]; values: Array<number | null>; prefix: number
}

// Only aggregation uses Friday slots. Charts keep the actual reporting date.
export function weeklyMonths(points: TimePoint[], today = new Date().toISOString().slice(0, 10)): ReportingMonth[] {
  const slots = new Map<string, TimePoint[]>()
  for (const p of points) {
    const d = new Date(`${p.date}T00:00:00Z`), weekday = (d.getUTCDay() + 6) % 7
    d.setUTCDate(d.getUTCDate() + 4 - weekday)
    const slot = d.toISOString().slice(0, 10)
    slots.set(slot, [...(slots.get(slot) || []), p])
  }
  const keys = [...slots.keys()].sort()
  if (!keys.length) return []
  const result: ReportingMonth[] = []
  for (let month = keys[0].slice(0, 7) + '-01'; month <= keys.at(-1)!; month = shiftMonths(month, 1)) {
    const next = shiftMonths(month, 1), d = new Date(`${month}T00:00:00Z`)
    d.setUTCDate(1 + (5 - d.getUTCDay() + 7) % 7)
    const expected: string[] = []
    while (d.toISOString().slice(0, 10) < next) {
      expected.push(d.toISOString().slice(0, 10))
      d.setUTCDate(d.getUTCDate() + 7)
    }
    const groups = expected.map(slot => slots.get(slot) || [])
    const ambiguousSlots = expected.filter((_, i) => groups[i].length > 1 || groups[i].some(p => [0, 6].includes(new Date(`${p.date}T00:00:00Z`).getUTCDay())))
    const reports = groups.map(group => group.length === 1 ? group[0] : undefined)
    const values = reports.map((p, i) => !ambiguousSlots.includes(expected[i]) && typeof p?.value === 'number' && Number.isFinite(p.value) ? p.value : null)
    const numeric = values.filter((v): v is number => v !== null)
    const firstMissing = values.indexOf(null), prefix = firstMissing < 0 ? values.length : firstMissing
    result.push({ date: month, value: numeric.length ? numeric.reduce((a, b) => a + b, 0) / numeric.length : null,
      status: numeric.length === expected.length && next <= today ? 'complete' : 'partial', reported: numeric.length,
      expected: expected.length, reportingDates: groups.flatMap(group => group.map(p => p.date)), ambiguousSlots, reportingSlots: expected, values, prefix })
  }
  return result
}

export function monthlyChange(months: ReportingMonth[], steps = 1) {
  const current = months.at(-1), previous = current && months.find(p => p.date === shiftMonths(current.date, -steps))
  if (!current || !previous || current.ambiguousSlots.length || previous.ambiguousSlots.length) return null
  if (current.status === 'complete' && previous.status === 'complete') return {
    change: current.value! - previous.value!,
    basis: 'complete months',
    reports: null
  }
  if (current.prefix !== current.reported || previous.prefix !== previous.reported) return null
  const count = Math.min(current.prefix, previous.prefix)
  if (!count) return null
  const sum = (values: Array<number | null>) => values.slice(0, count).reduce<number>((a, b) => a + b!, 0)
  return { change: (sum(current.values) - sum(previous.values)) / count, basis: 'matched leading reporting weeks', reports: count }
}

function completeWeekly(points: TimePoint[], today: string) {
  return new Map(weeklyMonths(points, today).filter(p => p.status === 'complete').map(p => [p.date, p.value!]))
}

// FRED daily data omit weekends/market holidays. Require a closed month,
// observations near both boundaries, and no gap longer than a long weekend.
function completeDaily(points: TimePoint[], today: string) {
  const groups = new Map<string, TimePoint[]>()
  for (const p of points) if (typeof p.value === 'number' && Number.isFinite(p.value)) {
    const month = p.date.slice(0, 7) + '-01'
    groups.set(month, [...(groups.get(month) || []), p])
  }
  return new Map([...groups].flatMap(([month, values]) => {
    values.sort((a, b) => a.date.localeCompare(b.date))
    const next = shiftMonths(month, 1)
    const covered = next <= today && Date.parse(values[0].date) - Date.parse(month) <= 3 * dayMs &&
      Date.parse(next) - Date.parse(values.at(-1)!.date) <= 4 * dayMs &&
      values.every((p, i) => i === 0 || Date.parse(p.date) - Date.parse(values[i - 1].date) <= 4 * dayMs)
    return covered ? [[month, values.reduce((sum, p) => sum + p.value!, 0) / values.length] as const] : []
  }))
}

export function drillingComparison(rigs: TimePoint[], production: TimePoint[], wti: TimePoint[], lag: number, today = new Date().toISOString().slice(0, 10)) {
  const r = completeWeekly(rigs, today), p = completeWeekly(production, today), w = completeDaily(wti, today)
  const months = weeklyMonths(rigs, today)
  if (!months.length) return []
  const result = []
  const growth = (now: number | undefined, before: number | undefined) => now != null && before != null && before > 0 ? (now / before - 1) * 100 : null
  for (let date = months[0].date; date <= months.at(-1)!.date; date = shiftMonths(date, 1)) {
    const rigDate = shiftMonths(date, -lag), prior = shiftMonths(date, -12)
    const count = r.get(date), prod = p.get(date)
    result.push({ date, value: r.get(rigDate) ?? null, production: prod ?? null, wti: w.get(date) ?? null,
      ratio: count != null && count > 0 && prod != null ? prod / count : null,
      rigGrowth: growth(count, r.get(prior)), productionGrowth: growth(prod, p.get(prior)) })
  }
  return result
}
