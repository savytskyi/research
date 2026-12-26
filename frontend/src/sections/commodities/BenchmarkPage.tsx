import { useMemo, useState } from 'react'
import { ChartFrame } from '@savytskyi/charts/components/ChartFrame'
import { CHART_CONFIG_VERSION, type ChartConfig } from '@savytskyi/charts/core/config'
import { resolveSeasonality, resolveTimeseries } from '@savytskyi/charts/core/resolve'
import type { SeriesDataset } from '@savytskyi/charts/core/types'
import { CategoryView } from '@savytskyi/charts/views/CategoryView'
import { getJson } from '../../charts/data/adapters'
import { SegmentedControl } from '../../components/Controls'
import { TimeSeriesView } from '@savytskyi/charts/views/TimeSeriesView'
import { PageHeader } from '../../components/PageHeader'
import { StatsStrip } from '../../components/StatsStrip'
import { useApi } from '../../hooks/useApi'
import { formatDate, formatValue } from '../../../shared/lib/format'
import { ageInDays, calendarReturns, latestValid } from '../../../shared/lib/stats'
import type { SeriesResponse } from '../../../shared/types/data'

const marketNames = { copper: 'Copper', gold: 'Gold', silver: 'Silver', corn: 'Corn', wheat: 'Wheat', soybeans: 'Soybeans' }
type Metal = keyof typeof marketNames
type View = 'history' | 'seasonality'

export default function BenchmarkPage({ metal }: { metal: Metal }) {
  const name = marketNames[metal]
  const isCopper = metal === 'copper'
  const isGrain = metal === 'corn' || metal === 'wheat' || metal === 'soybeans'
  const [benchmarkSource, setBenchmarkSource] = useState<'world_bank' | 'imf'>('world_bank')
  const usesImf = isCopper || (isGrain && benchmarkSource === 'imf')
  const benchmarkId = `commodities:${metal}-benchmark-${usesImf ? 'fred' : 'world_bank'}`
  const [view, setView] = useState<View>('history')
  const result = useApi((signal) => getJson<SeriesResponse & { syncStatus: string | null }>(
    `/api/commodities/${metal}/benchmark?source=${benchmarkSource}`, signal), [metal, benchmarkSource])
  const { error, loading } = result
  const data = loading || error ? null : result.data
  const resolved = useMemo(() => {
    if (!data) return null
    const dataset: SeriesDataset = {
      kind: 'series',
      meta: {
        id: benchmarkId, title: `${name} benchmark`, source: data.meta.source,
        unit: data.meta.unit, frequency: data.meta.frequency, timeBasis: 'period'
      },
      time: data.points.map(point => Date.parse(point.date)),
      value: data.points.map(point => point.value ?? null)
    }
    const datasets = new Map([[benchmarkId, dataset]])
    const config: ChartConfig = {
      version: CHART_CONFIG_VERSION, id: benchmarkId, title: dataset.meta.title,
      range: 'MAX', kind: view === 'history' ? 'timeseries' : 'seasonality',
      series: [{ dataset: benchmarkId }]
    }
    return view === 'history'
      ? resolveTimeseries(config, datasets, null)
      : resolveSeasonality({ ...config, seasonality: { alignment: 'month', years: 10, aggregate: 'last' } }, datasets)
  }, [benchmarkId, data, name, view])
  const latest = data ? latestValid(data.points) : null
  const stale = latest && ageInDays(latest.point.date, 'monthly') > 60

  return <div className="space-y-4">
    <PageHeader
      eyebrow={`Commodities · ${name}`}
      title={isCopper ? 'Global copper price' : `Monthly ${metal} benchmark`}
      subtitle={usesImf ? 'IMF monthly benchmark average in nominal U.S. dollars per metric tonne.'
        : isGrain ? `World Bank Pink Sheet monthly ${metal === 'wheat' ? 'U.S. soft red winter wheat' : metal} benchmark in nominal U.S. dollars per metric tonne.`
        : 'World Bank Pink Sheet monthly benchmark average in nominal U.S. dollars per troy ounce.'}
      sources={isCopper && !latest ? undefined : [usesImf ? 'imf_macro' : 'world_bank_pink_sheet']}
      dataThrough={latest?.point.date}
      updated={data?.meta.checkedAt ?? ''}
    />
    {isGrain ? <SegmentedControl value={benchmarkSource} onChange={setBenchmarkSource} label="Benchmark source"
      options={[{ value: 'world_bank', label: 'World Bank Pink Sheet' }, { value: 'imf', label: 'IMF benchmark' }]} /> : null}
    {data?.syncStatus && data.syncStatus !== 'ok' ? <p className="text-xs text-amber">Source sync · {data.syncStatus.replaceAll('_', ' ')}</p> : null}
    {stale ? <p className="text-xs text-amber">The latest stored benchmark is more than 60 days past its observation month.</p> : null}
    {latest && data ? <StatsStrip columns="grid-cols-1 sm:grid-cols-3" items={[
      { label: 'Latest monthly average', value: formatValue(latest.point.value, data.meta.unit), detail: formatDate(latest.point.date, true) },
      { label: 'Month-over-month', value: formatValue(calendarReturns(data.points, 1, 0)[latest.index].value, '%', true) },
      { label: 'Year-over-year', value: formatValue(calendarReturns(data.points, 12, 0)[latest.index].value, '%', true) }
    ]} /> : null}
    <ChartFrame title={view === 'history' ? `${name} benchmark history` : `${name} monthly seasonality`}
      status={loading ? 'loading' : error ? 'error' : 'ready'} error={error ?? undefined}
      empty={!latest} emptyLabel={usesImf ? "IMF benchmark unavailable. The direct feed requires opt-in." : "Benchmark history will appear after the first successful source sync."}
      notes={resolved?.kind === 'category' ? resolved.notes : undefined}
      toolbar={<SegmentedControl<View> value={view} onChange={setView} label="Benchmark view"
        options={[{ value: 'history', label: 'History' }, { value: 'seasonality', label: 'Seasonality' }]} />}>
      {resolved?.kind === 'timeseries' ? <TimeSeriesView resolved={resolved} brush height={360} /> : null}
      {resolved?.kind === 'category' ? <CategoryView resolved={resolved} height={360} /> : null}
    </ChartFrame>
    <p className="text-xs text-muted">
      {usesImf ? `International Monetary Fund, Global Price of ${name}. ` : 'World Bank Commodity Price Data. '}
      {usesImf ? (data?.meta.sourceCode ? <a href="https://data.imf.org/en/datasets/IMF.RES%3APCPS"
        className="text-accent-text underline">{data.meta.sourceCode}</a> : null)
        : <a href="https://www.worldbank.org/en/research/commodity-markets" className="text-accent-text underline">Monthly Pink Sheet</a>}
    </p>
  </div>
}
