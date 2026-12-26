import { useEffect, useState } from 'react'

type Result<T> = {
  identity: readonly unknown[]
  refreshKey: unknown
  data: T | null
  error: string | null
}

const noDependencies: readonly unknown[] = []

/** Dependencies identify the data. A refresh key reloads that same data in the background. */
export function useApi<T>(
  loader: (signal: AbortSignal) => Promise<T>,
  dependencies: readonly unknown[] = noDependencies,
  { refreshKey, retainOnError = false }: { refreshKey?: unknown; retainOnError?: boolean } = {}
) {
  const [result, setResult] = useState<Result<T> | null>(null)
  const [identity, setIdentity] = useState(() => [...dependencies])
  if (identity.length !== dependencies.length || identity.some((value, index) => !Object.is(value, dependencies[index]))) {
    setIdentity([...dependencies])
    setResult(null)
  }

  useEffect(() => {
    const controller = new AbortController()
    const { signal } = controller
    async function load() {
      try {
        const data = await loader(signal)
        if (!signal.aborted) setResult({ identity, refreshKey, data, error: null })
      } catch (reason) {
        if (signal.aborted) return
        const canceled = reason instanceof Error && reason.name === 'AbortError'
        setResult(previous => ({
          identity, refreshKey,
          data: (canceled || retainOnError) && previous?.identity === identity ? previous.data : null,
          error: canceled ? previous?.error ?? null : reason instanceof Error
            ? reason.name === 'TimeoutError' ? 'The request timed out.' : reason.message
            : 'Could not load data',
        }))
        controller.abort()
      }
    }
    void load()
    return () => controller.abort()
    // The request identity and refresh key determine when to call the latest loader.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [identity, refreshKey, retainOnError])

  const current = result?.identity === identity ? result : null
  const pending = !current || !Object.is(current.refreshKey, refreshKey)
  const data = current?.data ?? null
  return { data, error: pending ? null : current.error, loading: pending && data == null, refreshing: pending && data != null }
}
