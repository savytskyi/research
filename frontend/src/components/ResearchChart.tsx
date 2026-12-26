import { useMemo } from 'react'
import { resolveTimeseries } from '@savytskyi/charts/core/resolve'
import type { SeriesDataset } from '@savytskyi/charts/core/types'
import { TimeSeriesView } from '@savytskyi/charts/views/TimeSeriesView'

export function ResearchChart({ title, datasets, priceDirection }: { title: string; datasets: SeriesDataset[]; priceDirection?: boolean }) {
  const resolved = useMemo(() => {
    const visible = datasets.filter(dataset => dataset.value.some(value => value != null))
    if (visible.length === 0) return null
    return resolveTimeseries({
      version: 1, kind: 'timeseries', id: title, title, range: 'MAX',
      series: visible.map(dataset => ({ dataset: dataset.meta.id })),
    }, new Map(visible.map(dataset => [dataset.meta.id, dataset])), null)
  }, [datasets, title])
  return resolved ? <TimeSeriesView resolved={resolved} priceDirection={priceDirection} height={285} brush={datasets[0].time.length > 30} /> :
    <p className="py-4 text-sm text-muted">No observations are available for this chart.</p>
}
