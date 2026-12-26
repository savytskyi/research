import type { SourceFreshnessResponse } from '../../shared/types/dataSources'
import { resolveSources } from './sourceFreshness.ts'

// Change dots on charts, sections and tabs. A data change is a new source revision in reports/source_status.json
// (orchestration/freshness.py): values inserted or revised, including historical corrections and backfills; a sync
// that stored identical data raises nothing. A chart shows a dot while one of its sources has a revision above the
// one last viewed on that chart (orchestration/chart_reads.py); a section or tab shows one while any of its charts
// does. Nothing is recalculated here: charts read stored revisions and stored read state.

/** A chart's latest data-change revision: the newest change among its sources, and each source's revision. */
export type ChartRevision = { at: string | null; sources: Record<string, number> }

export function chartRevision(data: SourceFreshnessResponse | null | undefined, ids: string[] = [], catalog: string[] = []): ChartRevision {
  const revision: ChartRevision = { at: null, sources: {} }
  for (const id of resolveSources(data ?? null, ids, catalog)) {
    const source = data?.sources[id]
    if (!source) continue
    revision.sources[id] = source.revision ?? 0
    const at = source.last_updated
    if (at && Number.isFinite(Date.parse(at)) && (!revision.at || Date.parse(at) > Date.parse(revision.at))) revision.at = at
  }
  return revision
}

/** GET /api/chart-reads: what was viewed per chart, the starting revisions, and the charts last seen on each page. */
export type ReadState = {
  baseline: Record<string, number>
  charts: Record<string, { page: string; seen: Record<string, number>; read_at?: string }>
  pages: Record<string, ChartEntry[]>
}
/** A chart on a page: its read key and the source ids it shows. */
export type ChartEntry = { key: string; sources: string[] }

/** The revision of `source` last viewed on chart `key`; a chart never viewed counts as read up to the baseline. */
export function seenRevision(reads: ReadState, key: string, source: string) {
  return reads.charts[key]?.seen[source] ?? reads.baseline[source] ?? 0
}

/** Sources whose revision in `revisions` is above the one viewed on the chart. */
export function unreadSources(revisions: Record<string, number>, reads: ReadState | null | undefined, key: string | null) {
  if (!reads || !key) return []
  return Object.entries(revisions).filter(([source, revision]) => revision > seenRevision(reads, key, source)).map(([source]) => source)
}

/** The chart has data newer than what was viewed on it. No read state (loading or unavailable): no dot. */
export function chartUnread(revision: ChartRevision, reads: ReadState | null | undefined, key: string | null) {
  return unreadSources(revision.sources, reads, key).length > 0
}

/** Merges acknowledged revisions into a read state, never lowering one (optimistic update before the server answers). */
export function withReads(reads: ReadState, acks: Array<{ key: string; page: string; seen: Record<string, number> }>): ReadState {
  if (!acks.length) return reads
  const charts = { ...reads.charts }
  for (const ack of acks) {
    const seen = { ...(charts[ack.key]?.seen ?? {}) }
    for (const [source, revision] of Object.entries(ack.seen)) if (revision > (seen[source] ?? 0)) seen[source] = revision
    charts[ack.key] = { ...charts[ack.key], page: ack.page, seen }
  }
  return { ...reads, charts }
}

/** A source with changes not yet viewed, and the revision viewed (the change summary covers revisions above it). */
export type Unread = { source: string; seen: number }

/** The chart's unread sources with the revision last viewed on it. */
export function chartUnreadSources(revision: ChartRevision, reads: ReadState | null | undefined, key: string | null): Unread[] {
  if (!reads || !key) return []
  return unreadSources(revision.sources, reads, key).map((source) => ({ source, seen: seenRevision(reads, key, source) }))
}

/** Merges unread lists: one entry per source, from the oldest revision any of them viewed. */
export function mergeUnread(lists: Unread[][]): Unread[] {
  const out = new Map<string, number>()
  for (const list of lists) for (const { source, seen } of list) out.set(source, Math.min(out.get(source) ?? seen, seen))
  return [...out].map(([source, seen]) => ({ source, seen }))
}

/**
 * The page's unread sources. Its charts are those stored with earlier views plus the ones mounted now (`live`). A page
 * with no known chart (never viewed) is unread when one of its declared sources changed after the baseline. Once its
 * charts are known, only they count: a declared source no chart shows could never be read and would keep the dot lit.
 */
export function pageUnreadSources(data: SourceFreshnessResponse | null | undefined, reads: ReadState | null | undefined, page: string, sources: string[], live: ChartEntry[] = [], first = false): Unread[] {
  if (!data || !reads) return []
  const charts = new Map<string, ChartEntry>()
  for (const chart of [...(reads.pages[page] ?? []), ...live]) if (chart.sources.length) charts.set(chart.key, chart)
  const current = (source: string) => data.sources[source]?.revision ?? 0
  const found: Unread[] = []
  for (const chart of charts.values()) {
    for (const source of chart.sources) {
      const seen = seenRevision(reads, chart.key, source)
      if (current(source) > seen) {
        found.push({ source, seen })
        if (first) return found
      }
    }
  }
  if (!charts.size) {
    for (const source of resolveSources(data, sources)) {
      if (current(source) > (reads.baseline[source] ?? 0)) found.push({ source, seen: reads.baseline[source] ?? 0 })
    }
  }
  return mergeUnread([found])
}

/** A page shows a dot while one of its charts is unread. */
export function pageUnread(data: SourceFreshnessResponse | null | undefined, reads: ReadState | null | undefined, page: string, sources: string[], live: ChartEntry[] = []) {
  return pageUnreadSources(data, reads, page, sources, live, true).length > 0
}

/** A navigation entry: a leaf is a page with its declared sources; a parent has children and derives its dot from them. */
export type ChangeNode = { page?: string; sources?: string[]; children?: ChangeNode[] }

export function nodeChanged(data: SourceFreshnessResponse | null | undefined, reads: ReadState | null | undefined, node: ChangeNode,
  live: (page: string) => ChartEntry[] = () => []): boolean {
  if (node.children?.length) return node.children.some((child) => nodeChanged(data, reads, child, live))
  if (!node.page) return false
  return pageUnread(data, reads, node.page, node.sources ?? [], live(node.page))
}

/** A section's or tab's unread sources: those of all its pages, merged. */
export function nodeUnreadSources(data: SourceFreshnessResponse | null | undefined, reads: ReadState | null | undefined, node: ChangeNode,
  live: (page: string) => ChartEntry[] = () => []): Unread[] {
  if (node.children?.length) return mergeUnread(node.children.map((child) => nodeUnreadSources(data, reads, child, live)))
  if (!node.page) return []
  return pageUnreadSources(data, reads, node.page, node.sources ?? [], live(node.page))
}

/** Tooltip for a dot: when the data changed. */
export function changeTitle(revision: ChartRevision) {
  return revision.at ? `New or revised data since you last viewed this chart (${new Date(revision.at).toLocaleString()})` : 'New or revised data since you last viewed this chart'
}

/** Normalized page key for read state: the route path without a trailing slash. */
export function pageKey(pathname: string) {
  return pathname.length > 1 ? pathname.replace(/\/+$/, '') : pathname
}

/** A chart's read key: its page, the sources it declares, and its position among same-source charts on the page. */
export function chartKey(page: string, sources: string[], catalog: string[], index: number) {
  let signature = [...sources, ...catalog.map((name) => `@${encodeURIComponent(name)}`)].join(',')
  if (page.length + signature.length > 280) signature = `#${hash(signature)}`
  return `${page}|${signature}|${index}`
}

function hash(text: string) {
  let value = 5381
  for (let i = 0; i < text.length; i += 1) value = ((value * 33) ^ text.charCodeAt(i)) >>> 0
  return value.toString(36)
}
