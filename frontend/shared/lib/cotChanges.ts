import calendar from '../../../config/cot_calendar.json' with { type: 'json' }
import type { TimePoint } from '../types/data'

const MAX_WEEKLY_GAP_DAYS = 10
const DAY_MS = 86_400_000

/** Consecutive rows can be holiday-shifted, but cannot span a missing report week. */
export function adjacentCotReports(previous: string, current: string): boolean {
  const gap = (Date.parse(current) - Date.parse(previous)) / DAY_MS
  return gap > 0 && gap <= MAX_WEEKLY_GAP_DAYS && cotWeek(current) - cotWeek(previous) === 1
}

/** Use the published change when provided. An explicit null means unavailable. */
export function cotWeeklyChange(previous: TimePoint | undefined, current: TimePoint, key: string, publishedChange?: number | null): number | null {
  if (!previous || !adjacentCotReports(previous.date, current.date)) return null
  const first = previous[key]
  const last = current[key]
  if (typeof first !== 'number' || !Number.isFinite(first) || typeof last !== 'number' || !Number.isFinite(last)) return null
  const change = publishedChange === undefined ? last - first : publishedChange
  return Number.isFinite(change) ? change : null
}

export const cotWeek = (date: string) => Math.floor((Date.parse(date) / DAY_MS + 3) / 7)

export function finalCot(date: string, ice = false) {
  if (ice || date < calendar.cftcStart) return true
  const single = calendar.cftcSkippedPositions.some(day => cotWeek(day) === cotWeek(date))
  return new Date(date).getUTCDay() === (single ? 1 : 3)
}

export function weeklyCot<T extends { date: string }>(points: T[], ice = false, live = false) {
  return points.filter((p, i) => finalCot(p.date, ice) || (live && i === points.length - 1))
}

export function reportChange(previous: TimePoint | undefined, current: TimePoint, key: string) {
  const a = previous?.[key], b = current[key]
  return typeof a === 'number' && typeof b === 'number' && Number.isFinite(b - a) ? b - a : null
}
