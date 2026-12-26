import { dateInZone } from '../lib/format.ts'
import type { EnergyPoint } from '../types/energy.ts'
import type { CalendarPage } from './calendar.ts'

export const rateProducts = {
  ZQ: 'Fed Funds · monthly average EFFR',
  SR3: 'SOFR · three-month compounded',
  ER3: '€STR · three-month compounded',
  SO3: 'SONIA · three-month compounded',
}
export type RateProduct = keyof typeof rateProducts

export const policyFutures: Readonly<Record<string, readonly RateProduct[]>> = {
  US: ['ZQ', 'SR3'], EA: ['ER3'], GB: ['SO3'],
}

export type RateBar = {
  product: RateProduct
  conId: number
  contract: string
  session: string
  start: string
  end: string
  price: number
  implied: number
  volume: number
}

const dayMs = 86_400_000
const days = (from: string, to: string) => (Date.parse(to) - Date.parse(from)) / dayMs
const dayAfter = (day: string) => new Date(Date.parse(day) + dayMs).toISOString().slice(0, 10)

type Cycle = { start: string; end: string; from: number; to: number; direction: 'Tightening' | 'Easing' }

export function policyCycles(points: EnergyPoint[], maxGapDays: number) {
  const cycles: Cycle[] = []
  let previous: EnergyPoint | undefined
  let active: Cycle | undefined
  for (const point of points) {
    if (point.value == null || !previous || previous.value == null || days(previous.date, point.date) > maxGapDays) {
      active = undefined
    } else {
      const change = point.value - previous.value
      if (Math.abs(change) >= 0.00001) {
        const direction = change > 0 ? 'Tightening' : 'Easing'
        if (active?.direction === direction) {
          active.end = point.date
          active.to = point.value
        } else {
          active = { start: point.date, end: point.date, from: previous.value, to: point.value, direction }
          cycles.push(active)
        }
      }
    }
    previous = point
  }
  return cycles.reverse()
}

export function nextFedOdds(bars: RateBar[], effr: EnergyPoint[], calendar: CalendarPage, now: Date) {
  const today = dateInZone(now, 'America/New_York')
  if (!calendar.updated_at || +now - Date.parse(calendar.updated_at) > 3 * dayMs ||
      calendar.unavailable.includes('us-fed')) return null
  const meetings = calendar.releases.filter(row => row.event === 'us-fed')
  const meeting = meetings.filter(row => row.date >= today && row.actual == null &&
    (!row.scheduled_at || Date.parse(row.scheduled_at) > +now)).sort((a, b) => a.date.localeCompare(b.date))[0]
  if (!meeting?.scheduled_at || meeting.date < today || Date.parse(meeting.scheduled_at) <= +now) return null
  const month = meeting.date.slice(0, 7)
  const session = bars.filter(bar => bar.product === 'ZQ').at(-1)?.session
  if (!session || session >= meeting.date || days(session, today) > 4) return null
  const candidates = bars.filter(bar => bar.product === 'ZQ' && bar.session === session && bar.start.slice(0, 7) === month)
  const bar = candidates[0]
  if (candidates.length !== 1 || bar.volume < 100 || meetings.some(row => row !== meeting && row.date >= bar.start && row.date < bar.end)) return null

  // A decision first affects EFFR the next day. Limit leverage from thin slices of the month.
  const effective = dayAfter(meeting.date)
  const preDays = days(bar.start, effective)
  const postDays = days(effective, bar.end)
  if (preDays < 7 || postDays < 7) return null
  const known = new Map(effr.filter(point => point.value != null && point.date < session)
    .map(point => [point.date, point.value!]))
  const anchor = [...known].sort(([a], [b]) => a.localeCompare(b)).at(-1)
  if (!anchor || days(anchor[0], session) > 4) return null

  let preSum = 0
  for (let day = bar.start; day < effective; day = dayAfter(day)) {
    const rate = day <= anchor[0] ? known.get(day) : anchor[1]
    if (rate == null) return null
    preSum += rate
  }
  const after = (bar.implied * (preDays + postDays) - preSum) / postDays
  const change = after - anchor[1]
  const move = Math.abs(change) / 0.25
  // Exclude the rounding-sensitive boundaries and cases the two-outcome model cannot fit.
  if (!Number.isFinite(move) || move < 0.05 || move > 0.95) return null
  return { date: meeting.date, session, change: change > 0 ? 'Hike' : 'Cut', probability: move, after }
}
