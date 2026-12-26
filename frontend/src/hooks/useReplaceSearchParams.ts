import { useSearchParams } from 'react-router-dom'

/** Change a filter in place while preserving the other URL parameters. */
export function useReplaceSearchParams() {
  const [params, setParams] = useSearchParams()
  const update = (key: string, value: string | null) => {
    const next = new URLSearchParams(params)
    if (value) next.set(key, value)
    else next.delete(key)
    setParams(next, { replace: true })
  }
  return [params, update] as const
}
