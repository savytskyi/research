import { useEffect, useState } from 'react'
import type { ChartDataset, LoadState } from '@savytskyi/charts/core/types'
import { loadDataset } from './adapters.ts'

/** Loads every dataset ID; the newest ID list wins and earlier requests are aborted. */
export function useDatasets(ids: readonly string[], revision = 0): LoadState<Map<string, ChartDataset>> {
  const key = [...new Set(ids)].join('|')
  const [state, setState] = useState<{ key: string; value: LoadState<Map<string, ChartDataset>> }>({ key: '', value: { status: 'loading' } })
  useEffect(() => {
    const unique = key ? key.split('|') : []
    const controller = new AbortController()
    setState({ key, value: { status: 'loading' } })
    Promise.all(unique.map(async id => [id, await loadDataset(id, controller.signal)] as const)).then(entries => {
      if (!controller.signal.aborted) setState({ key, value: { status: 'ready', data: new Map(entries) } })
    }).catch((error: unknown) => {
      if (!controller.signal.aborted) setState({ key, value: { status: 'error', message: error instanceof Error ? error.message : String(error) } })
    })
    return () => controller.abort()
  }, [key, revision])
  return state.key === key ? state.value : { status: 'loading' }
}
