import { fetchJson } from '../lib/http.ts'
import { useEffect, useState } from 'react'
import type { SyncProgressResponse } from '../../shared/lib/syncProgress'

// Steps finish every few seconds to minutes; poll fast only while a tier is running.
const ACTIVE_MS = 5_000
const IDLE_MS = 30_000

/** undefined while loading; null when the progress could not be read. */
export function useSyncProgress() {
  const [progress, setProgress] = useState<SyncProgressResponse | null | undefined>(undefined)
  useEffect(() => {
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout> | undefined
    const refresh = async () => {
      if (document.hidden) return
      const result = await fetchJson<SyncProgressResponse>('/api/sync-progress', { cache: 'no-store', signal: controller.signal })
        .catch(() => null)
      if (controller.signal.aborted) return
      setProgress(result)
      clearTimeout(timer)
      timer = setTimeout(refresh, result?.runs.some((run) => run.alive) ? ACTIVE_MS : IDLE_MS)
    }
    const visibilityChanged = () => {
      clearTimeout(timer)
      if (!document.hidden) void refresh()
    }
    void refresh()
    document.addEventListener('visibilitychange', visibilityChanged)
    return () => {
      controller.abort()
      clearTimeout(timer)
      document.removeEventListener('visibilitychange', visibilityChanged)
    }
  }, [])
  return progress
}
