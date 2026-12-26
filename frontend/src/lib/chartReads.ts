import { fetchApi } from './http.ts'
import { chartKey, withReads, type ChartEntry, type ReadState } from './changeIndicators.ts'

// Browser side of read tracking (server/chartReads.ts): the shared read state, the charts mounted on the current
// page, and a batched queue of acknowledgements. A chart is acknowledged by useChartRead once it has been on screen
// for READ_AFTER_MS in the active, focused tab of a person's browser; this module only stores and sends.

export const READ_AFTER_MS = 2000
const REFRESH_MS = 60_000
const FLUSH_DELAY_MS = 3000
const MAX_PAGE_LENGTH = 200

type Ack = { key: string; page: string; seen: Record<string, number> }
type Tracker = { element: HTMLElement; page: string; signature: string; declared: [string[], string[]]; sources: string[]; key: string | null }

let state: ReadState | null | undefined
let loading: Promise<void> | null = null
let loadedAt = 0
let version = 0
const listeners = new Set<() => void>()
const trackers = new Set<Tracker>()
const queue = new Map<string, Ack>()
// Pages whose mounted charts are recorded once per page load, so a section's dot knows which charts it waits for
// even when nothing on the page was unread (lib/changeIndicators.ts pageUnreadSources).
const notedPages = new Set<string>()
const pagesToRecord = new Set<string>()
let flushTimer: ReturnType<typeof setTimeout> | null = null
let sending = false
let humanInput = false
let refused = false
let started = false

function notify() {
  version += 1
  for (const listener of listeners) listener()
}

export function subscribe(listener: () => void) {
  listeners.add(listener)
  start()
  return () => {
    listeners.delete(listener)
  }
}

export function snapshot() {
  return version
}

/** undefined while loading, null when unavailable; includes acknowledgements not yet confirmed by the server. */
export function readState(): ReadState | null | undefined {
  return state ? withReads(state, [...queue.values()]) : state
}

async function load(force = false) {
  if (loading || (!force && Date.now() - loadedAt < REFRESH_MS)) return loading ?? undefined
  loading = fetchApi('/api/chart-reads', { cache: 'no-store' })
    .then(async (response) => { state = response.ok ? await response.json() as ReadState : (state ?? null) })
    .catch(() => { state = state ?? null })
    .finally(() => {
      loading = null
      loadedAt = Date.now()
      notify()
    })
  return loading
}

// ----------------------------------------------------------------------------- who may acknowledge
/**
 * Browser drivers (Playwright, Puppeteer, Selenium, WebDriver-based agents) set navigator.webdriver; headless browsers
 * say so in the user agent. Neither ever acknowledges, and the server refuses them too.
 */
export function automatedBrowser(nav: { webdriver?: boolean; userAgent?: string } = typeof navigator === 'undefined' ? {} : navigator) {
  return Boolean(nav.webdriver) || /HeadlessChrome|Headless|PhantomJS|Electron|jsdom/i.test(nav.userAgent ?? '')
}

/** The tab is visible and focused, a person has used mouse, keyboard or touch in it, and it is not driven by automation. */
export function canAcknowledge() {
  if (refused || typeof document === 'undefined' || automatedBrowser()) return false
  return humanInput && document.visibilityState === 'visible' && document.hasFocus()
}

function start() {
  if (started || typeof window === 'undefined') return
  started = true
  // Only input the browser generated (isTrusted) counts; script-dispatched events never do.
  const onInput = (event: Event) => {
    if (!event.isTrusted || humanInput) return
    humanInput = true
    notify()
  }
  for (const type of ['pointermove', 'pointerdown', 'keydown', 'wheel', 'touchstart']) window.addEventListener(type, onInput, { capture: true, passive: true })
  const onActivity = () => {
    if (document.visibilityState === 'hidden') flush(true)
    else void load()
    notify()
  }
  document.addEventListener('visibilitychange', onActivity)
  window.addEventListener('focus', onActivity)
  window.addEventListener('blur', onActivity)
  window.addEventListener('pagehide', () => flush(true))
  setInterval(() => {
    if (document.visibilityState === 'visible') void load()
  }, REFRESH_MS)
  void load(true)
}

/** Enough of the chart is on screen: half of it, or 40 % of the viewport for a chart taller than that. */
export function visibleEnough(rect: { width: number; height: number }, visible: { width: number; height: number }, viewportHeight: number) {
  if (!rect.width || !rect.height || !visible.width || !visible.height) return false
  return visible.height >= Math.min(rect.height * 0.5, viewportHeight * 0.4)
}

// ----------------------------------------------------------------------------- charts on the page
let keysPending = false

/** Assigns read keys: same page and declared sources are numbered in document order. */
function assignKeys() {
  keysPending = false
  const groups = new Map<string, Tracker[]>()
  for (const tracker of trackers) {
    const group = `${tracker.page}\n${tracker.signature}`
    groups.set(group, [...(groups.get(group) ?? []), tracker])
  }
  let changed = false
  for (const group of groups.values()) {
    group.sort((a, b) => a.element === b.element ? 0 : a.element.compareDocumentPosition(b.element) & Node.DOCUMENT_POSITION_FOLLOWING ? -1 : 1)
    group.forEach((tracker, index) => {
      const key = chartKey(tracker.page, tracker.declared[0], tracker.declared[1], index)
      if (tracker.key !== key) {
        tracker.key = key
        changed = true
      }
    })
  }
  if (changed) notify()
}

function scheduleKeys() {
  if (keysPending) return
  keysPending = true
  queueMicrotask(assignKeys)
}

export function registerChart(element: HTMLElement, page: string, sources: string[], catalog: string[]) {
  const tracker: Tracker = { element, page, signature: JSON.stringify([sources, catalog]), declared: [sources, catalog], sources: [], key: null }
  if (page.length > MAX_PAGE_LENGTH) return { tracker, update: () => {}, unregister: () => {} }
  trackers.add(tracker)
  scheduleKeys()
  return {
    tracker,
    update(resolved: string[]) {
      if (tracker.sources.join() === resolved.join()) return
      tracker.sources = resolved
      notify()
    },
    unregister() {
      trackers.delete(tracker)
      scheduleKeys()
      notify()
    }
  }
}

/** Charts mounted now on `page`, with the source ids they resolved. */
export function liveCharts(page: string): ChartEntry[] {
  return [...trackers].filter((tracker) => tracker.page === page && tracker.key).map((tracker) => ({ key: tracker.key!, sources: tracker.sources }))
}

// ----------------------------------------------------------------------------- acknowledgements
/** Queues "chart `key` was viewed at these revisions"; sent in one batch a few seconds later. */
export function acknowledge(ack: Ack) {
  if (!canAcknowledge()) return
  const pending = queue.get(ack.key)
  const seen = { ...(pending?.seen ?? {}) }
  for (const [source, revision] of Object.entries(ack.seen)) seen[source] = Math.max(seen[source] ?? 0, revision)
  queue.set(ack.key, { ...ack, seen })
  notify()
  if (!flushTimer) flushTimer = setTimeout(() => flush(false), FLUSH_DELAY_MS)
}

/** Records the charts mounted on `page` (once per page load); same rules as an acknowledgement, marks nothing read. */
export function notePage(page: string) {
  if (notedPages.has(page) || !canAcknowledge()) return
  notedPages.add(page)
  pagesToRecord.add(page)
  if (!flushTimer) flushTimer = setTimeout(() => flush(false), FLUSH_DELAY_MS)
}

function flush(leaving: boolean) {
  if (flushTimer) {
    clearTimeout(flushTimer)
    flushTimer = null
  }
  if ((!queue.size && !pagesToRecord.size) || (sending && !leaving)) return
  const reads = [...queue.values()]
  const recorded = [...pagesToRecord]
  pagesToRecord.clear()
  const pages = [...new Set([
    ...reads.map((read) => read.page),
    ...recorded
  ])].map((page) => ({
    page,
    charts: liveCharts(page).filter((chart) => chart.sources.length)
  }))
    .filter((page) => page.charts.length)
  if (!reads.length && !pages.length) return
  sending = true
  fetchApi('/api/chart-reads', {
    method: 'POST', keepalive: leaving, cache: 'no-store',
    headers: { 'Content-Type': 'application/json', 'X-Chart-Read': '1' },
    body: JSON.stringify({ reads, pages })
  }).then(async (response) => {
    if (response.ok) {
      state = await response.json() as ReadState
      loadedAt = Date.now()
      // Keep acknowledgements queued meanwhile; drop the ones the server now holds.
      for (const read of reads) if (queue.get(read.key) === read) queue.delete(read.key)
    } else if (response.status === 403 || response.status === 400) {
      // Refused (automation, acknowledgements disabled) or invalid: drop the batch; after a refusal stop for this page load.
      if (response.status === 403) refused = true
      for (const read of reads) if (queue.get(read.key) === read) queue.delete(read.key)
    }
  }).catch(() => {}).finally(() => {
    sending = false
    notify()
    if (queue.size && !flushTimer) flushTimer = setTimeout(() => flush(false), FLUSH_DELAY_MS * 5)
  })
}
