import type { PublicationCalendar, SourceFreshness, SourceFreshnessResponse } from '../../shared/types/dataSources'
import { observation, relative } from './dataSources.ts'

export const UNKNOWN = 'Unknown'

export type FreshnessField = { label: string; value: string; title?: string }

// toLocaleString/toLocaleDateString build a new Intl.DateTimeFormat per call (~0.2 ms each; a Market Pulse load
// formats hundreds of freshness dates). One formatter per option set gives the same text: these options already
// name date fields, so the methods add no defaults to them.
let dayFormat: Intl.DateTimeFormat | undefined
let instantFormat: Intl.DateTimeFormat | undefined

function day(value: string) {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(value)
  if (!match) return value
  dayFormat ??= new Intl.DateTimeFormat(undefined, { weekday: 'short', day: '2-digit', month: 'short', timeZone: 'UTC' })
  return dayFormat.format(new Date(Date.UTC(Number(match[1]), Number(match[2]) - 1, Number(match[3]))))
}

/** Local wall-clock instant with its zone, e.g. "Thu, Nov 12, 17:00 GMT+1". */
function instant(value: string) {
  const date = new Date(value)
  if (Number.isNaN(date.getTime())) return value
  instantFormat ??= new Intl.DateTimeFormat(undefined, {
    weekday: 'short',
    day: '2-digit',
    month: 'short',
    hour: '2-digit',
    minute: '2-digit',
    timeZoneName: 'short'
  })
  return instantFormat.format(date)
}

/** A publisher date: with its time when the calendar states one, the day alone for estimates. */
export function publicationDate(value: string | null | undefined, calendar: PublicationCalendar | null, basis?: string | null) {
  if (!value || !calendar) return UNKNOWN
  const text = calendar.time_known ? instant(value) : day(value)
  const qualifier = basis === 'released' ? 'released' : basis === 'estimated' || calendar.approximate ? 'approx.' : null
  return qualifier ? `${text} (${qualifier})` : text
}

/** Standard freshness fields followed by any measured source availability. */
export function freshnessFields(source: SourceFreshness, now: number = Date.now()): FreshnessField[] {
  const publication = source.publication
  const calendarText = [publication?.basis, publication?.note].filter(Boolean).join('. ') ||
    `No publisher calendar is recorded${source.release ? `; the publisher's stated cadence: ${source.release}` : ''}.`
  return [
    {
      label: 'Last updated',
      value: source.last_updated ? `${instant(source.last_updated)} (${relative(source.last_updated, now)})` : UNKNOWN,
      title: source.last_updated
        ? `New or revised values stored (${source.last_updated_basis ?? 'basis not recorded'}). Not the time of the last sync run.`
        : 'No data change has been recorded yet. Sync runs that stored nothing new do not count.'
    },
    {
      label: 'Data through',
      value: source.data_through ? `${observation(source.data_through)}${source.data_through_stale ? ' (stale)' : ''}` : UNKNOWN,
      title: source.data_through_basis ? `Latest market observation: ${source.data_through_basis}. Not a collection or check time.` : 'Latest observation or report period'
    },
    { label: 'Last expected', value: publicationDate(publication?.last_expected, publication, publication?.last_basis), title: calendarText },
    { label: 'Next expected', value: publicationDate(publication?.next_expected, publication, publication?.next_basis), title: calendarText },
    ...(publication?.available_at ? [{
      label: publication.availability_quality === 'archive_copy_only' ? 'NODD archive copy timestamp' : 'Complete edition available on NODD',
      value: instant(publication.available_at),
      title: [publication.available_basis, publication.note].filter(Boolean).join('. ')
    }] : [])
  ]
}

/** Our collection schedule, shown apart from the publisher's. */
export function collectionText(source: SourceFreshness, now: number = Date.now()) {
  const { rule, next_check: next, last_success: success } = source.collection
  if (rule === 'Manual entry') return 'Collection: Manual entry'
  const parts = [rule ? `Collection: ${rule}` : 'Collection schedule: Unknown']
  if (next) parts.push(`next check ${relative(next, now)}`)
  parts.push(`last successful sync ${success ? relative(success, now) : UNKNOWN.toLowerCase()}`)
  return parts.join(' · ')
}

/**
 * The collapsed one-line summary for the primary source of a chart. `updated` (optional) replaces the registry's
 * "Updated" time with a page's own collector timestamp; an empty string omits "Updated" rather than print Unknown.
 */
export function freshnessSummary(source: SourceFreshness, now: number = Date.now(), updated?: string) {
  const [, through, , next] = freshnessFields(source, now)
  const at = updated ?? source.last_updated
  return [
    ...(updated === '' ? [] : [`Updated: ${at ? relative(at, now) : UNKNOWN}`]),
    `Data through: ${through.value}`,
    ...(source.publication?.calendar === 'reported' ? [] : [`Next expected: ${next.value}`])
  ].join(' · ')
}

/** Registry ids for explicit ids plus energy catalog / provider names, de-duplicated, in order. */
export function resolveSources(data: SourceFreshnessResponse | null, ids: string[] = [], catalog: string[] = []) {
  const out: string[] = []
  for (const id of [...ids, ...catalog.flatMap((name) => data?.catalog?.[name] ?? [])]) if (!out.includes(id)) out.push(id)
  return out
}
