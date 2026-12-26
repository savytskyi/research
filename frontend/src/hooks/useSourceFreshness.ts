import { cachedJson } from '../lib/http.ts'
import { useEffect, useRef, useState } from 'react'
import type { SourceFreshnessResponse } from '../../shared/types/dataSources'

// One shared request for every chart freshness line on a page, refreshed after a minute.
const MAX_AGE_MS = 60_000
const get = cachedJson({ ttlMs: MAX_AGE_MS, maxEntries: 1, cache: 'no-store' })

/** undefined while loading; null when the report could not be read. */
export function useSourceFreshness() {
  const [data, setData] = useState<SourceFreshnessResponse | null | undefined>(undefined)
  useEffect(() => {
    const controller = new AbortController()
    const refresh = () => {
      get<SourceFreshnessResponse>('/api/data-sources/freshness', controller.signal).catch(() => null).then((result) => {
        if (!controller.signal.aborted) setData(result)
      })
    }
    refresh()
    const timer = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return
      refresh()
    }, MAX_AGE_MS)
    return () => {
      controller.abort()
      clearInterval(timer)
    }
  }, [])
  return data
}

/**
 * A value derived from the same shared report by `select` (a module-level function), starting at select(undefined).
 * The caller re-renders only when the derived value changes (compared as JSON), not on every one-minute refresh, so a
 * component that needs one small part of the report (e.g. release calendars) does not redraw its whole subtree.
 */
export function useSourceFreshnessValue<T>(select: (data: SourceFreshnessResponse | null | undefined) => T): T {
  const selectRef = useRef(select)
  selectRef.current = select
  const [state, setState] = useState(() => {
    const value = select(undefined)
    return { key: JSON.stringify(value), value }
  })
  useEffect(() => {
    const controller = new AbortController()
    const refresh = () => {
      get<SourceFreshnessResponse>('/api/data-sources/freshness', controller.signal).catch(() => null).then((result) => {
        if (controller.signal.aborted) return
        const value = selectRef.current(result)
        const key = JSON.stringify(value)
        setState(previous => previous.key === key ? previous : { key, value })
      })
    }
    refresh()
    const timer = setInterval(() => {
      if (typeof document !== 'undefined' && document.hidden) return
      refresh()
    }, MAX_AGE_MS)
    return () => {
      controller.abort()
      clearInterval(timer)
    }
  }, [])
  return state.value
}
