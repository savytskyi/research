import { readFile, stat } from 'node:fs/promises'
import path from 'node:path'
import { dateInZone } from '../../shared/lib/format.ts'
import type { CalendarPage, Release } from '../../shared/macro/calendar.ts'

type PublishedCalendar = Omit<CalendarPage, 'total' | 'unavailable'> & {
  sources: Record<string, { status: string }>
}

const cache = new Map<string, { modified: number; size: number; snapshot: Promise<PublishedCalendar> }>()

async function loadCalendar(root: string) {
  const file = path.join(root, 'data/clean/macro_calendar/current.json')
  try {
    const { mtimeMs, size } = await stat(file)
    const previous = cache.get(file)
    if (previous?.modified === mtimeMs && previous.size === size) return await previous.snapshot
    const snapshot = readFile(file, 'utf8').then(json => JSON.parse(json) as PublishedCalendar)
    cache.set(file, { modified: mtimeMs, size, snapshot })
    return await snapshot
  } catch (error) {
    cache.delete(file)
    if ((error as NodeJS.ErrnoException).code === 'ENOENT') return null
    throw error
  }
}

function elapsed(row: Release, now: Date, publisherToday: Map<string, string>) {
  if (row.actual != null) return true
  if (row.scheduled_at) return Date.parse(row.scheduled_at) <= +now
  const zone = row.publisher_timezone || 'UTC'
  let today = publisherToday.get(zone)
  if (!today) {
    today = dateInZone(now, zone)
    publisherToday.set(zone, today)
  }
  return row.date < today
}

function calendarSummary({ revisions, ...row }: Release) {
  return { ...row, latest_revision: revisions?.at(-1) }
}

export function selectReleases(calendar: PublishedCalendar, search: URLSearchParams, now: Date) {
  const event = search.get('event')
  const history = event || search.get('view') === 'history'
  const from = search.get('from') || ''
  const to = search.get('to') || ''
  const filter = ['country', 'category', 'importance'] as const
  let zone = search.get('zone') || 'UTC'
  try {
    dateInZone(now, zone)
  } catch {
    zone = 'UTC'
  }
  const today = new Map<string, string>()
  const localDates = new Map<string, string>()
  const dayOf = (row: Release) => {
    if (!row.scheduled_at) return row.date
    let day = localDates.get(row.scheduled_at)
    if (!day) {
      day = dateInZone(row.scheduled_at, zone)
      localDates.set(row.scheduled_at, day)
    }
    return day
  }
  const start = from
  const releases = calendar.releases.filter(row => {
    if (event && row.event !== event) return false
    const definition = calendar.events[row.event]
    if (filter.some(field => search.get(field) && search.get(field) !== definition[field])) return false
    if (search.get('view') !== 'all' && elapsed(row, now, today) !== Boolean(history)) return false
    if (!start && !to) return true
    const day = dayOf(row)
    return (!start || day >= start) && (!to || day <= to)
  })
  releases.sort((a, b) => dayOf(a).localeCompare(dayOf(b)) ||
    (a.scheduled_at ?? '').localeCompare(b.scheduled_at ?? '') || a.event.localeCompare(b.event))
  if (history || search.get('view') === 'all') releases.reverse()
  const requested = Number(search.get('offset'))
  const offset = Number.isSafeInteger(requested) && requested >= 0 ? requested : 0
  return {
    updated_at: calendar.updated_at, events: calendar.events, total: releases.length,
    releases: releases.slice(offset, offset + 50).map(row => event ? row : calendarSummary(row)),
    unavailable: Object.entries(calendar.sources).filter(([, state]) => state.status !== 'ok').map(([name]) => name),
  } satisfies CalendarPage
}

export async function macroCalendar(root: string, search: URLSearchParams) {
  const snapshot = await loadCalendar(root)
  const event = search.get('event')
  if (event && snapshot && !Object.hasOwn(snapshot.events, event)) {
    return { status: 404, body: { error: 'Economic event not found' } }
  }
  return { status: 200, body: snapshot ? selectReleases(snapshot, search, new Date()) :
    { updated_at: null, events: {}, releases: [], total: 0, unavailable: [] } satisfies CalendarPage }
}
