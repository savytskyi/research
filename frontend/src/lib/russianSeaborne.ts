import type { TimePoint } from '../../shared/types/data'

/** Calendar gaps remain null so chart lines cannot interpolate missing AIS days. */
export function russianCalendarHistory(rows: TimePoint[], keys: string[], maxDays: number): TimePoint[] {
  const daily = new Map(rows.map(row => [row.date, row]))
  const days = [...daily.keys()].filter(day => /^\d{4}-\d{2}-\d{2}$/.test(day) && Number.isFinite(Date.parse(day))).sort()
  if (!days.length) return []
  const end = Date.parse(days.at(-1)!)
  const start = Math.max(Date.parse(days[0]), end - (maxDays - 1) * 86400000)
  const out: TimePoint[] = []
  for (let at = start; at <= end; at += 86400000) {
    const date = new Date(at).toISOString().slice(0, 10)
    out.push(daily.get(date) || { date, ...Object.fromEntries(keys.map(key => [key, null])) })
  }
  return out
}
