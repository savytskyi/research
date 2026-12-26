import { cachedJson } from '../lib/http.ts'
import { useEffect, useState } from 'react'
import type { SyncStatusResponse } from '../../shared/lib/syncStatus'

// One shared request for every Freshness badge on a page, refreshed after a minute
// so a long-open tab notices a sync that finished or failed meanwhile.
const MAX_AGE_MS = 60_000
const get = cachedJson({ ttlMs: MAX_AGE_MS, maxEntries: 1, cache: 'no-store' })

/** undefined while loading; null when the status could not be read. */
export function useSyncStatus() {
  const [status, setStatus] = useState<SyncStatusResponse | null | undefined>(undefined)
  useEffect(() => {
    const controller = new AbortController()
    const refresh = () => {
      get<SyncStatusResponse>('/api/sync-status', controller.signal).catch(() => null).then((result) => {
        if (!controller.signal.aborted) setStatus(result)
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
  return status
}
