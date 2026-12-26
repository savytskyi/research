import { useContext, useEffect, useRef, useState, useSyncExternalStore } from 'react'
import { UNSAFE_LocationContext as LocationContext } from 'react-router-dom'
import { chartUnreadSources, pageKey, unreadSources, type ChartRevision } from '../lib/changeIndicators'
import { acknowledge, canAcknowledge, notePage, READ_AFTER_MS, readState, registerChart, snapshot, subscribe, visibleEnough } from '../lib/chartReads'

/** Re-renders on read-state, focus, visibility and mounted-chart changes. */
export function useReadStore() {
  useSyncExternalStore(subscribe, snapshot, snapshot)
  return readState()
}

/**
 * Read tracking for one chart. `ref` goes on the chart's freshness line; the chart is the line's parent element.
 * The revision acknowledged is the one present when the chart mounted (what it displays): a newer revision that
 * arrives while it is open stays unread. The dot follows the current revision. `ready`: the line is rendered.
 */
export function useChartRead<T extends HTMLElement>(sources: string[], catalog: string[], revision: ChartRevision, ready: boolean) {
  const ref = useRef<T>(null)
  // The route path; null outside a router (server-rendered tests), where nothing is tracked.
  const pathname = (useContext(LocationContext) as { location?: { pathname: string } } | null)?.location?.pathname
  const page = pathname ? pageKey(pathname) : null
  const reads = useReadStore()
  const signature = JSON.stringify([sources, catalog])
  const [chart, setChart] = useState<ReturnType<typeof registerChart> | null>(null)
  const [displayed, setDisplayed] = useState<Record<string, number> | null>(null)
  const [visible, setVisible] = useState(false)

  useEffect(() => {
    const element = ref.current
    if (!element || !page) return
    const [ids, names] = JSON.parse(signature) as [string[], string[]]
    const registered = registerChart(element, page, ids, names)
    setChart(registered)
    setDisplayed(null)
    return () => {
      registered.unregister()
      setChart(null)
    }
  }, [page, signature, ready])

  const resolved = Object.keys(revision.sources).sort().join(',')
  useEffect(() => {
    chart?.update(resolved ? resolved.split(',') : [])
  }, [chart, resolved])
  useEffect(() => {
    if (ready && !displayed && Object.keys(revision.sources).length) setDisplayed(revision.sources)
  }, [ready, displayed, revision.sources])

  useEffect(() => {
    const target = ref.current?.parentElement ?? ref.current
    if (!target || typeof IntersectionObserver === 'undefined') return
    const observer = new IntersectionObserver(([entry]) => {
      setVisible(entry.isIntersecting && visibleEnough(entry.boundingClientRect, entry.intersectionRect, window.innerHeight))
    }, { threshold: [0, 0.1, 0.25, 0.4, 0.5, 0.75, 1] })
    observer.observe(target)
    return () => {
      observer.disconnect()
      setVisible(false)
    }
  }, [ready])

  const key = chart?.tracker.key ?? null
  const pending = Boolean(displayed && key && unreadSources(displayed, reads, key).length)
  const eligible = canAcknowledge()
  useEffect(() => {
    if (!visible || !pending || !eligible || !key || !displayed) return
    const timer = setTimeout(() => {
      if (canAcknowledge() && page) acknowledge({ key, page, seen: displayed })
    }, READ_AFTER_MS)
    return () => clearTimeout(timer)
  }, [visible, pending, eligible, key, page, displayed])

  // A chart on screen also records which charts its page shows (marks nothing read).
  useEffect(() => {
    if (!visible || !eligible || !key || !page) return
    const timer = setTimeout(() => {
      if (canAcknowledge()) notePage(page)
    }, READ_AFTER_MS)
    return () => clearTimeout(timer)
  }, [visible, eligible, key, page])

  // Unread sources with the revision last viewed on this chart: the dot and its change summary.
  return { ref, unread: chartUnreadSources(revision, reads, key) }
}
