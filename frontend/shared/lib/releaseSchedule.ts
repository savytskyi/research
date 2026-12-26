import cot from '../../../config/cot_calendar.json' with { type: 'json' }
/**
 * Release-calendar freshness: is a newer observation already due from the source?
 *
 * Mirrors lib/release_schedule.py. Times are the publishers' scheduled release
 * times (New York for EIA/CFTC/Baker Hughes, London for ICE Futures Europe). A grace period separates "awaiting"
 * (release time passed, not yet collected) from "overdue".
 *
 * Holiday shifts are not computed here. Pass the source's backend calendar
 * (`publication` of /api/data-sources/freshness: the scheduler's holiday-aware
 * release instants from config/data_sources.json) and the expected instant is the
 * backend's; without it the plain weekday rule is used and `basis` reads 'rule'.
 */
export type ReleaseScheduleId =
  | 'eia_wpsr' | 'eia_wngsr' | 'cftc_cot' | 'ice_cot' | 'baker_hughes'
  | 'fred_daily' | 'jodi_monthly' | 'gacc_monthly' | 'mysteel_weekly'

const DAY = 86_400_000

export type ReleaseState = 'current' | 'awaiting' | 'overdue'

export type ReleaseStatus = {
  state: ReleaseState
  /** Period the next release covers (an observation date, not a release date). */
  nextObservation: string
  /** When that release is expected: a schedule, not the time it was actually received. */
  expectedAt: string
  overdueAt: string
  rule: string
  /** 'calendar': expectedAt is the backend's configured release instant (holiday-aware); 'rule': the plain weekday rule. */
  basis: 'calendar' | 'rule'
}

/** The backend's publisher release instants around now (a source's freshness `publication` block). */
export type ReleaseCalendar = { last_expected?: string | null; next_expected?: string | null; reference_overrides?: Record<string, string> }
export type ReleaseCalendars = Partial<Record<ReleaseScheduleId, ReleaseCalendar | null | undefined>>

/** Release schedules -> config/data_sources.json source ids whose publication calendar they follow. */
export const SCHEDULE_SOURCE: Record<ReleaseScheduleId, string> = {
  eia_wpsr: 'eia_weekly', eia_wngsr: 'eia_gas_weekly', cftc_cot: 'cftc_cot', ice_cot: 'ice_cot', baker_hughes: 'baker_hughes',
  fred_daily: 'pricing', jodi_monthly: 'jodi', gacc_monthly: 'gacc', mysteel_weekly: 'mysteel'
}

/**
 * How far the backend instant may sit from the plain rule and still be the same release. Weekly: a holiday only
 * delays (Friday -> Monday, Wednesday -> Thursday). JODI: official IEF dates around the ~20th. Approximate
 * calendars (FRED, GACC, Mysteel) are not aligned: their backend rule is no more exact than this one. Gas storage
 * can be moved earlier or later by EIA's published exceptions.
 */
const ALIGN: Partial<Record<ReleaseScheduleId, [before: number, after: number]>> = {
  eia_wpsr: [12 * 3_600_000, 4 * DAY], eia_wngsr: [2 * DAY, 4 * DAY], cftc_cot: [12 * 3_600_000, 4 * DAY], ice_cot: [12 * 3_600_000, 4 * DAY],
  baker_hughes: [3 * DAY, 4 * DAY], jodi_monthly: [12 * DAY, 12 * DAY]
}

/** Calendars keyed by schedule from the freshness response's sources (missing sources stay undefined). */
export function releaseCalendars(sources: Record<string, { publication?: ReleaseCalendar | null } | undefined> | null | undefined): ReleaseCalendars {
  const out: ReleaseCalendars = {}
  for (const [schedule, id] of Object.entries(SCHEDULE_SOURCE) as Array<[ReleaseScheduleId, string]>) {
    const publication = sources?.[id]?.publication
    if (publication) out[schedule] = publication
  }
  return out
}


function parseDay(value: string) {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(value)
  if (!match) return null
  return Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3]))
}

function ymd(ms: number) {
  return new Date(ms).toISOString().slice(0, 10)
}

function addMonths(ms: number, months: number, day = 1) {
  const date = new Date(ms)
  return Date.UTC(date.getUTCFullYear(), date.getUTCMonth() + months, day)
}

/** UTC instant of a New York wall-clock time on the given UTC calendar day. */
export function newYorkTime(dayMs: number, hour: number, minute = 0) {
  return zonedTime('America/New_York', dayMs, hour, minute)
}

/** UTC instant of a London wall-clock time on the given UTC calendar day (ICE Futures Europe). */
export function londonTime(dayMs: number, hour: number, minute = 0) {
  return zonedTime('Europe/London', dayMs, hour, minute)
}

function zonedTime(timeZone: string, dayMs: number, hour: number, minute: number) {
  const date = new Date(dayMs)
  const wall = Date.UTC(date.getUTCFullYear(), date.getUTCMonth(), date.getUTCDate(), hour, minute)
  const format = new Intl.DateTimeFormat('en-US', {
    timeZone, hourCycle: 'h23',
    year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit'
  })
  let guess = wall
  for (let pass = 0; pass < 2; pass += 1) {
    const parts = Object.fromEntries(format.formatToParts(new Date(guess)).map((part) => [part.type, part.value]))
    const shown = Date.UTC(Number(parts.year), Number(parts.month) - 1, Number(parts.day), Number(parts.hour), Number(parts.minute))
    guess += wall - shown
  }
  return guess
}

type Rule = { next: number; expected: number; overdue: number; rule: string }

export function cotScheduledTime(position: number, ice: boolean) {
  const day = ymd(position)
  if (day < cot.cftcStart) return null
  if (ice) return cot.iceMondayNoonPositions.includes(day)
    ? londonTime(position + 6 * DAY, 12) : londonTime(position + 3 * DAY, 18, 30)
  if (cot.cftcSkippedPositions.includes(day) || ![1, 3].includes(new Date(position).getUTCDay())) return null
  return newYorkTime(position + (cot.cftcDelayedPositions.includes(day) ? 5 : 2) * DAY, 15, 30)
}

function rule(schedule: ReleaseScheduleId, observation: number): Rule {
  switch (schedule) {
    case 'eia_wpsr': {
      // Week ending Friday; WPSR Wednesday 10:30 ET, Thursday after a holiday.
      const next = observation + 7 * DAY
      return { next, expected: newYorkTime(next + 5 * DAY, 10, 30), overdue: newYorkTime(next + 6 * DAY, 13, 0),
        rule: 'EIA WPSR: Wednesday 10:30 ET after the week ending Friday (holiday: Thursday)' }
    }
    case 'eia_wngsr': {
      // Week ending Friday; Weekly Natural Gas Storage Report Thursday 10:30 ET. Holiday exceptions
      // are supplied by the source calendar when available.
      const next = observation + 7 * DAY
      return { next, expected: newYorkTime(next + 6 * DAY, 10, 30), overdue: newYorkTime(next + 7 * DAY, 13, 0),
        rule: 'EIA Weekly Natural Gas Storage Report: Thursday 10:30 ET after the week ending Friday (holiday weeks follow EIA\'s schedule)' }
    }
    case 'cftc_cot': {
      if (ymd(observation) >= '2026-12-08') {
        let next = observation + DAY
        while (ymd(next) < cot.cftcStart || ![1, 3].includes(new Date(next).getUTCDay()) || cot.cftcSkippedPositions.includes(ymd(next))) next += DAY
        const expected = cotScheduledTime(next, false)!
        return { next, expected, overdue: expected + DAY, rule: 'CFTC Wednesday and Friday 15:30 ET for Monday and Wednesday positions, subject to exceptions' }
      }
      // Tuesday positions; Friday 15:30 ET, the following Monday after a U.S. federal holiday.
      const next = observation + 7 * DAY
      return { next, expected: newYorkTime(next + 3 * DAY, 15, 30), overdue: newYorkTime(next + 6 * DAY, 17, 0),
        rule: 'CFTC Commitments of Traders: Friday 15:30 ET for Tuesday positions (U.S. holiday: Monday)' }
    }
    case 'ice_cot': {
      // ICE Futures Europe: Friday 18:30 London, independent of the CFTC (a U.S. holiday does not move it).
      const next = observation + 7 * DAY
      if (ymd(next) >= cot.cftcStart) {
        const expected = cotScheduledTime(next, true)!
        return { next, expected, overdue: expected + DAY, rule: 'ICE Friday 18:30 London for Tuesday positions, subject to exceptions' }
      }
      return { next, expected: londonTime(next + 3 * DAY, 18, 30), overdue: newYorkTime(next + 6 * DAY, 17, 0),
        rule: 'ICE Commitments of Traders: Friday 18:30 London for Tuesday positions (not delayed by U.S. holidays)' }
    }
    case 'baker_hughes': {
      // Holiday reports may be dated earlier than the nominal Friday.
      const weekday = (new Date(observation).getUTCDay() + 6) % 7
      const next = observation + (11 - weekday) * DAY
      return { next, expected: newYorkTime(next, 13, 0), overdue: newYorkTime(next + 3 * DAY, 17, 0),
        rule: 'Baker Hughes: Friday 13:00 ET, with published holiday exceptions' }
    }
    case 'fred_daily': {
      // Approximate: FRED's EIA spot and Fed dollar series post with a lag of days.
      const weekday = new Date(observation).getUTCDay()
      const next = observation + (weekday === 5 ? 3 : weekday === 6 ? 2 : 1) * DAY
      return { next, expected: next + 3 * DAY, overdue: next + 8 * DAY,
        rule: 'Daily spot schedule is approximate. Updates typically follow the observation by several days.' }
    }
    case 'jodi_monthly': {
      // Approximate: JODI's mid-month update first adds month M about seven weeks after it ends.
      const next = addMonths(observation, 1)
      return { next, expected: addMonths(next, 2, 20), overdue: addMonths(next, 3, 10),
        rule: 'JODI: month M usually first appears in the ~20th-of-month update two months later' }
    }
    case 'gacc_monthly': {
      // Approximate: English bulletin tables post late in the following month; January
      // is released combined with February.
      let next = addMonths(observation, 1)
      if (new Date(next).getUTCMonth() === 0) next = addMonths(next, 1)
      return { next, expected: addMonths(next, 1, 25), overdue: addMonths(next, 2, 10),
        rule: 'GACC: monthly tables late in the following month; January is combined with February' }
    }
    case 'mysteel_weekly': {
      // Survey articles publish on the survey day, Beijing afternoon.
      const next = observation + 7 * DAY
      return { next, expected: next + 12 * 3_600_000, overdue: next + 3 * DAY,
        rule: 'Mysteel / Longzhong: weekly survey article on the survey date (Beijing time)' }
    }
  }
}

/** The backend instant that is the same release as the plain-rule ``expected``, or null. */
export function alignRelease(schedule: ReleaseScheduleId, expected: number, calendar?: ReleaseCalendar | null) {
  const window = ALIGN[schedule]
  if (!window || !calendar) return null
  const candidates = [calendar.last_expected, calendar.next_expected]
    .map((value) => (value ? Date.parse(value) : NaN))
    .filter((value) => Number.isFinite(value) && value >= expected - window[0] && value <= expected + window[1])
  return candidates.length ? Math.min(...candidates) : null
}

export function releaseStatus(schedule: ReleaseScheduleId, observationDate: string, now: number = Date.now(),
  calendar?: ReleaseCalendar | null): ReleaseStatus | null {
  const observation = parseDay(observationDate)
  if (observation == null) return null
  const { next, expected: planned, overdue: plannedOverdue, rule: text } = rule(schedule, observation)
  const overrides = schedule === 'eia_wngsr' ? calendar?.reference_overrides : undefined
  const override = overrides?.[ymd(next)]
  const actual = overrides
    ? (override && Number.isFinite(Date.parse(override)) ? Date.parse(override) : null)
    : (schedule === 'cftc_cot' || schedule === 'ice_cot') && ymd(next) >= cot.cftcStart
      ? planned : alignRelease(schedule, planned, calendar)
  // The grace period moves with the release: a holiday-delayed report is not overdue a day early.
  const expected = actual ?? planned
  const overdue = plannedOverdue + (expected - planned)
  const state: ReleaseState = now >= overdue ? 'overdue' : now >= expected ? 'awaiting' : 'current'
  return { state, nextObservation: ymd(schedule === 'baker_hughes' ? actual ?? next : next), expectedAt: new Date(expected).toISOString(),
    overdueAt: new Date(overdue).toISOString(), rule: text, basis: actual == null ? 'rule' : 'calendar' }
}

// The weekly H.10 release carries daily observations. Mirror lib/release_schedule.py.
const FRED_H10 = new Set(['DTWEXBGS', 'DTWEXAFEGS', 'DTWEXEMEGS', 'DEXUSEU', 'DEXJPUS', 'DEXUSUK', 'DEXCAUS', 'DEXSZUS', 'DEXUSAL',
  'DEXCHUS', 'DEXINUS', 'DEXBZUS', 'DEXMXUS', 'DEXKOUS', 'DEXSFUS', 'DEXTAUS', 'DEXSIUS', 'DEXMAUS', 'DEXTHUS',
  'DEXSDUS', 'DEXNOUS', 'DEXUSNZ'])

/** Energy-catalog sources whose publication calendar is known. */
export function scheduleForEnergySource(source: string, frequency: string, seriesId?: string): ReleaseScheduleId | null {
  if (source === 'EIA' && frequency === 'weekly') return seriesId?.startsWith('NW2_EPG0_SWO_') ? 'eia_wngsr' : 'eia_wpsr'
  if ((source === 'CFTC' || source === 'CFTC TFF') && frequency === 'weekly') return 'cftc_cot'
  if (source === 'ICE' && frequency === 'weekly') return 'ice_cot'
  if (source === 'BakerHughes' && frequency === 'weekly') return 'baker_hughes'
  if (source === 'FRED' && frequency === 'daily' && !FRED_H10.has(seriesId ?? '')) return 'fred_daily'
  if (source === 'JODI' && frequency === 'monthly') return 'jodi_monthly'
  if (source === 'GACC' && frequency === 'monthly') return 'gacc_monthly'
  if (source === 'Mysteel' && frequency === 'weekly') return 'mysteel_weekly'
  return null
}
