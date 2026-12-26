import { ordinal } from '@savytskyi/charts/core/value-format'
export { changeUnit, compactNumber, formatValue, ordinal, percentileTick } from '@savytskyi/charts/core/value-format'
import { format, parseISO } from 'date-fns'

export function dateInZone(stamp: string | Date, zone: string) {
  const parts = new Intl.DateTimeFormat('en', { timeZone: zone, year: 'numeric', month: '2-digit', day: '2-digit' })
    .formatToParts(new Date(stamp))
  return ['year', 'month', 'day'].map(type => parts.find(part => part.type === type)?.value).join('-')
}

export function formatDate(value: string, monthly = false) {
  try {
    return format(parseISO(value), monthly ? 'MMM yyyy' : 'dd MMM yyyy')
  } catch {
    return value
  }
}

export function formatOrdinal(value: number | null | undefined, fallback = '—') {
  if (value == null || !Number.isFinite(value)) return fallback
  return ordinal(value)
}

export function ordinalPercentile(value: number | null | undefined) {
  if (value == null || !Number.isFinite(value)) return 'No data'
  return `${ordinal(value)} percentile`
}

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

/** "2026-07" or "2026-07-15" -> "Jul 2026". */
export const monthLabel = (period: string | null | undefined) =>
  period ? `${MONTHS[Number(period.slice(5, 7)) - 1]} ${period.slice(0, 4)}` : '—'

/** An instant to the minute: "2026-07-15 08:30 UTC". */
export const utcMinute = (instant: string | number) => `${new Date(instant).toISOString().slice(0, 16).replace('T', ' ')} UTC`
