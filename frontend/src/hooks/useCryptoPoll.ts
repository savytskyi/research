import { useEffect, useState } from 'react'
import { getCrypto } from '../lib/cryptoMarketData'

export function useCryptoPoll<T>(path: string, interval: number, timeout = 35_000, { retainOnError = false, enabled = true }: { retainOnError?: boolean; enabled?: boolean } = {}) {
  const [result, setResult] = useState<{ path: string; data: T }>()
  const [failure, setFailure] = useState<{ path: string; message: string }>()
  useEffect(() => {
    if (!enabled) return
    const controller = new AbortController()
    let timer: number
    let pending = false
    const refresh = async () => {
      if (document.hidden || pending) return
      pending = true
      try {
        const data = await getCrypto<T>(path, AbortSignal.any([controller.signal, AbortSignal.timeout(timeout)]))
        if (!controller.signal.aborted) {
          setResult({ path, data })
          setFailure(undefined)
        }
      } catch (error) {
        if (!controller.signal.aborted && !(error instanceof Error && error.name === 'AbortError')) {
          if (!retainOnError) setResult(undefined)
          setFailure({ path, message: error instanceof Error
            ? error.name === 'TimeoutError' ? 'The request timed out.' : error.message
            : 'Crypto data could not be loaded.' })
        }
      } finally {
        pending = false
        if (!controller.signal.aborted && !document.hidden) timer = window.setTimeout(refresh, interval)
      }
    }
    const visibilityChanged = () => {
      window.clearTimeout(timer)
      if (!document.hidden) void refresh()
    }
    void refresh()
    document.addEventListener('visibilitychange', visibilityChanged)
    return () => {
      controller.abort()
      window.clearTimeout(timer)
      document.removeEventListener('visibilitychange', visibilityChanged)
    }
  }, [path, interval, timeout, retainOnError, enabled])
  return { data: enabled && result?.path === path ? result.data : undefined, failed: failure?.path === path, error: failure?.path === path ? failure.message : undefined }
}
