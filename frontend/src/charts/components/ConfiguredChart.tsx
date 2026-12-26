import { useMemo, useState } from 'react'
import { ConfiguredDatasetChart } from '@savytskyi/charts'
import type { ChartConfig } from '@savytskyi/charts/core/config'
import { registerDefaultAdapters } from '../data/sources.ts'
import { useDatasets } from '../data/useDatasets.ts'
import { ChartFrame } from '@savytskyi/charts/components/ChartFrame'

registerDefaultAdapters()

const SUBTITLES: Partial<Record<ChartConfig['kind'], string>> = {
  ohlcv: 'Candlesticks · volume', heatmap: 'Year × month heatmap', seasonality: 'Seasonality', scatter: 'Scatter',
  histogram: 'Distribution', curve: 'Curve', returns: 'Monthly return statistics',
}

export function ConfiguredChart({ config, height = 360 }: { config: ChartConfig; height?: number }) {
  const [attempt, setAttempt] = useState(0)
  const state = useDatasets(config.series.map(s => s.dataset), attempt)
  const datasets = useMemo(() => state.status === 'ready' ? [...state.data.values()] : [], [state])
  if (state.status !== 'ready') {
    return <ChartFrame
      title={config.title}
      subtitle={SUBTITLES[config.kind]}
      status={state.status}
      error={state.status === 'error' ? state.message : undefined}
      context={config.series.map(s => s.label ?? s.dataset).join(' · ')}
      retry={state.status === 'error' ? () => setAttempt(n => n + 1) : undefined}
      height={height}
    />
  }
  return <ConfiguredDatasetChart config={config} datasets={datasets} height={height} />
}
