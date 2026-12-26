import type { ChangeEntry, ChangeItem, SourceFreshnessResponse } from '../../shared/types/dataSources'
import type { Unread } from './changeIndicators.ts'

// What changed since a chart, section or tab was last viewed, in a few short lines. Built only from each source's
// stored change log (the `changes` of its freshness block, orchestration/freshness.py): no data is read or compared here.

export type SourceSummary = { source: string; name: string; lines: string[]; at: string | null; datasets: string[] }
export type ChangeSummary = { sources: SourceSummary[]; more: number; at: string | null }

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec']

type Period = { year: string; month?: number; day?: number; text: string }

function parsePeriod(value: string): Period {
  const match = /^(\d{4})(?:-(\d{2})(?:-(\d{2}))?)?/.exec(value)
  if (!match || !/^\d{4}(-\d{2}(-\d{2}([T ].*)?)?)?$/.test(value)) return { year: match?.[1] ?? value, text: value }
  const [, year, month, day] = match
  if (!month) return { year, text: year }
  const name = MONTHS[Number(month) - 1]
  return day ? {
    year,
    month: Number(month),
    day: Number(day),
    text: `${Number(day)} ${name} ${year}`
  } : {
    year,
    month: Number(month),
    text: `${name} ${year}`
  }
}

/** A period as text: "25 Oct 2024", "Oct 2026", "2025", "2026-Q3". */
export function formatPeriod(value: string) {
  return parsePeriod(value).text
}

/** A period range, as short as it stays unambiguous: "2023–2025", "Jan–Oct 2026", "28 Oct–4 Nov 2026", "4 Nov 2026". */
export function formatRange(from?: string | null, to?: string | null) {
  if (!from || !to) return from ? formatPeriod(from) : to ? formatPeriod(to) : ''
  const a = parsePeriod(from), b = parsePeriod(to)
  if (a.text === b.text) return a.text
  if (a.year !== b.year) return `${a.year}–${b.year}`
  if (a.month === undefined || b.month === undefined) return `${a.text}–${b.text}`
  if (a.day === undefined || b.day === undefined) return `${MONTHS[a.month - 1]}–${MONTHS[b.month - 1]} ${a.year}`
  return a.month === b.month ? `${a.day}–${b.day} ${MONTHS[a.month - 1]} ${a.year}` : `${a.day} ${MONTHS[a.month - 1]}–${b.day} ${MONTHS[b.month - 1]} ${a.year}`
}

function plural(count: number, one: string, many = `${one}s`) {
  return `${count.toLocaleString('en-US')} ${count === 1 ? one : many}`
}

type Tally = { entries: number; count: number; known: boolean; ranged: boolean; from?: string; to?: string; released?: string }

function tally(entries: ChangeEntry[]) {
  const kinds = new Map<ChangeItem['kind'], Tally>()
  let through: string | null = null
  for (const entry of entries) {
    const to = entry.through?.to
    if (to && (!through || to > through)) through = to
    for (const item of entry.items ?? []) {
      const total = kinds.get(item.kind) ?? { entries: 0, count: 0, known: true, ranged: true }
      total.entries += 1
      if (typeof item.count === 'number') total.count += item.count
      else total.known = false
      // A range only when every item of the kind had one: never a partial range that looks complete.
      if (!item.from || !item.to) total.ranged = false
      if (item.from && (!total.from || item.from < total.from)) total.from = item.from
      if (item.to && (!total.to || item.to > total.to)) total.to = item.to
      if (item.released && (!total.released || item.released > total.released)) total.released = item.released
      kinds.set(item.kind, total)
    }
  }
  for (const total of kinds.values()) if (!total.ranged) {
    delete total.from
    delete total.to
  }
  return { kinds, through }
}

/** One source's lines, e.g. ["New report · data through 30 Oct 2026", "16 new observations", "Historical data revised: 2023–2025"]. */
export function describeEntries(entries: ChangeEntry[], missing = 0): string[] {
  const { kinds, through } = tally(entries)
  const lines: string[] = []
  const report = kinds.get('report')
  const tail = (range: string) => range ? `: ${range}` : ''
  if (report) {
    const head = report.entries === 1 ? 'New report' : `${report.entries} new reports`
    const when = report.released ? ` (released ${formatPeriod(report.released)})` : ''
    lines.push(`${head}${when}${through ? ` · data through ${formatPeriod(through)}` : ''}`)
  }
  const observations = kinds.get('observations')
  if (observations) {
    const head = observations.known && observations.count ? plural(observations.count, 'new observation') : 'New observations'
    const range = formatRange(observations.from, observations.to) || (!report && through ? `through ${formatPeriod(through)}` : '')
    lines.push(`${head}${range ? (observations.from ? ` (${range})` : ` ${range}`) : ''}`)
  }
  const backfill = kinds.get('backfill')
  if (backfill) {
    const head = backfill.known && backfill.count ? `Backfill: ${plural(backfill.count, 'older observation')}` : 'Backfill of older observations'
    const range = formatRange(backfill.from, backfill.to)
    lines.push(`${head}${range ? ` (${range})` : ''}`)
  }
  const added = kinds.get('added')
  if (added) lines.push(added.known && added.count ? `${plural(added.count, 'observation')} added` : 'Observations added')
  const revision = kinds.get('revision')
  if (revision) {
    const count = revision.known && revision.count ? ` (${plural(revision.count, 'value')})` : ''
    lines.push(`Historical data revised${tail(formatRange(revision.from, revision.to))}${count}`)
  }
  if (kinds.has('change') && !lines.length) lines.push('Data updated')
  if (missing > 0) lines.push(lines.length ? `+ ${plural(missing, 'earlier change')} without details` : 'Data updated')
  return lines
}

/** Summaries of the unread sources, most recent change first; at most `limit` sources, the rest counted. */
export function summarizeChanges(data: SourceFreshnessResponse | null | undefined, unread: Unread[], limit = 4): ChangeSummary {
  const sources: SourceSummary[] = []
  for (const { source, seen } of unread) {
    const item = data?.sources[source]
    if (!item) continue
    const current = item.revision ?? 0
    if (current <= seen) continue
    const entries = (item.changes ?? []).filter((entry) => entry.revision > seen && entry.revision <= current)
    const missing = current - seen - new Set(entries.map((entry) => entry.revision)).size
    const datasets = [...new Set(entries.flatMap((entry) => entry.datasets ?? []))]
    const at = entries.reduce<string | null>(
      (latest, entry) => entry.at && (!latest || Date.parse(entry.at) > Date.parse(latest)) ? entry.at : latest,
      null
    ) ?? item.last_updated
    sources.push({ source, name: item.name, lines: describeEntries(entries, missing), at, datasets })
  }
  sources.sort((a, b) => (b.at ? Date.parse(b.at) : 0) - (a.at ? Date.parse(a.at) : 0))
  const at = sources[0]?.at ?? null
  return { sources: sources.slice(0, limit), more: Math.max(0, sources.length - limit), at }
}

/** The summary as one line of plain text (accessible label, native tooltip fallback). */
export function summaryText(summary: ChangeSummary) {
  if (!summary.sources.length) return 'New or revised data since you last viewed this'
  const parts = summary.sources.map((item) => `${item.name}: ${item.lines.join('; ')}`)
  if (summary.more) parts.push(`+${summary.more} more source${summary.more === 1 ? '' : 's'}`)
  return parts.join('. ')
}
