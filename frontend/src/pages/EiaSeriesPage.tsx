import { EiaPetroleum } from '../components/EiaPetroleum'
import { useMemo, useState } from 'react'
import { Link, useParams } from 'react-router-dom'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { seriesMetadata } from '../../shared/config/seriesMetadata'
import { filterRange, currentStats, transformSeries, weeklySeasonality, type RangeKey } from '../../shared/lib/stats'
import { changeUnit, formatDate, formatValue, ordinalPercentile } from '../../shared/lib/format'
import { describeSeries } from '../lib/signals'
import { LoadingState, ErrorState } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { ResearchActions } from '../components/ResearchActions'
import { inventoryActions } from '../lib/researchActions.ts'
import { Freshness } from '../components/Freshness'
import { StatsStrip } from '../components/StatsStrip'
import { RangeControl, SegmentedControl } from '../components/Controls'
import { TimeSeriesChart } from '../components/TimeSeriesChart'
import { SeriesExplanation } from '../components/SeriesExplanation'
import { AssessmentBadge, MovementBadge } from '../components/SignalBadge'

const routeToDataset: Record<string, string> = {
  'crude-stocks': 'us_commercial_crude_stocks_weekly',
  cushing: 'cushing_crude_stocks_weekly',
  production: 'us_crude_production_weekly',
  imports: 'us_crude_imports_weekly',
  exports: 'us_crude_exports_weekly',
  'refinery-inputs': 'us_refiner_crude_inputs_weekly',
  'refinery-utilization': 'us_refinery_utilization_weekly',
  gasoline: 'us_gasoline_stocks_weekly',
  'gasoline-demand': 'us_gasoline_product_supplied_weekly',
  distillates: 'us_distillate_stocks_weekly',
  'distillate-demand': 'us_distillate_product_supplied_weekly',
  'jet-fuel': 'us_jetfuel_product_supplied_weekly',
  spr: 'us_spr_crude_stocks_weekly',
  padd2: 'padd2_crude_stocks_weekly',
  padd3: 'padd3_crude_stocks_weekly',
  'gas-storage': 'us_working_gas_storage_weekly'
}

type EiaMode = 'level' | 'change' | 'average4' | 'yoy' | 'seasonality' | 'percentile' | 'zscore'

const modeOptions: Array<{ value: EiaMode; label: string }> = [
  { value: 'level', label: 'Level' },
  { value: 'change', label: 'Weekly change' },
  { value: 'average4', label: '4-week average' },
  { value: 'yoy', label: 'YoY change' },
  { value: 'seasonality', label: 'Seasonality' },
  { value: 'percentile', label: 'Percentile' },
  { value: 'zscore', label: 'Z-score' }
]

const related: Record<string, Array<[string, string]>> = {
  us_commercial_crude_stocks_weekly: [
    [
      'Cushing inventories',
      '/eia/cushing'
    ],
    [
      'PADD 2',
      '/eia/padd2'
    ],
    [
      'PADD 3',
      '/eia/padd3'
    ],
    [
      'Refinery inputs',
      '/eia/refinery-inputs'
    ]
  ],
  us_gasoline_stocks_weekly: [
    [
      'Gasoline product supplied',
      '/eia/gasoline-demand'
    ],
    [
      'Distillate stocks',
      '/eia/distillates'
    ],
    [
      'Refinery utilization',
      '/eia/refinery-utilization'
    ]
  ],
  us_gasoline_product_supplied_weekly: [
    [
      'Gasoline stocks',
      '/eia/gasoline'
    ],
    [
      'Refinery inputs',
      '/eia/refinery-inputs'
    ],
    [
      'Jet fuel demand',
      '/eia/jet-fuel'
    ]
  ],
  us_crude_imports_weekly: [
    [
      'U.S. crude exports',
      '/eia/exports'
    ],
    [
      'Supply / demand monitor',
      '/eia/supply-demand'
    ],
    [
      'Commercial crude stocks',
      '/eia/crude-stocks'
    ]
  ],
  us_crude_exports_weekly: [
    [
      'U.S. crude imports',
      '/eia/imports'
    ],
    [
      'Supply / demand monitor',
      '/eia/supply-demand'
    ],
    [
      'Commercial crude stocks',
      '/eia/crude-stocks'
    ]
  ],
  padd2_crude_stocks_weekly: [['PADD 3', '/eia/padd3'], ['Cushing', '/eia/cushing'], ['U.S. commercial crude', '/eia/crude-stocks']],
  us_working_gas_storage_weekly: [
    [
      'Storage report reactions',
      '/commodities/natural-gas/storage-reports'
    ],
    [
      'U.S. gas supply & demand',
      '/commodities/natural-gas/balance'
    ],
    [
      'Henry Hub spot',
      '/markets/henry-hub'
    ],
    [
      'European gas storage & LNG',
      '/energy/gas-lng'
    ],
    [
      'Gas rig count',
      '/rigs/gas'
    ],
    [
      'Weather & degree days',
      '/energy/weather'
    ]
  ]
}

export function EiaSeriesPage() {
  const { slug = 'crude-stocks' } = useParams()
  const datasetId = routeToDataset[slug] || routeToDataset['crude-stocks']
  const definition = seriesMetadata[datasetId]
  const { data, error, loading } = useApi(signal => api.eia(datasetId, signal), [datasetId])
  const [range, setRange] = useState<RangeKey>('5Y')
  const [mode, setMode] = useState<EiaMode>('level')

  const stats = useMemo(() => data ? currentStats(data.points) : null, [data])
  const signal = useMemo(() => data ? describeSeries(data.points, definition) : null, [data, definition])
  const chartData = useMemo(() => {
    if (!data) return []
    if (mode === 'seasonality') return weeklySeasonality(data.points)
    return filterRange(transformSeries(data.points, mode, 'weekly'), range)
  }, [data, mode, range])

  const petroleumSection = slug === 'production' ? 'production' : slug === 'imports' ? 'trade' : [
    'crude-stocks',
    'gasoline',
    'distillates'
  ].includes(slug) ? 'inventories' : null
  if (loading) return <LoadingState label={`Loading ${definition.name}…`} />
  if (error || !data) return <div className="space-y-4">
    <ErrorState message={error || 'No dataset returned'} />
    {petroleumSection ? <EiaPetroleum
      section={petroleumSection}
      country="US"
    /> : null}
  </div>
  const chartUnit = mode === 'percentile' ? 'percentile' : mode === 'zscore' ? 'z-score' : mode === 'change' || mode === 'yoy' ? changeUnit(definition.unit) : definition.unit
  const chartSeries = mode === 'seasonality' ? [
    { key: 'band', name: '5Y min–max', color: '#4cc9f0', type: 'area' as const, fillOpacity: 0.08 },
    { key: 'average', name: '5Y average', color: '#94a3b8', dashed: true },
    { key: 'previous', name: 'Previous year', color: '#f5b942' },
    { key: 'current', name: 'Current year', color: '#4cc9f0' }
  ] : [{
    key: 'value',
    name: modeOptions.find((item) => item.value === mode)?.label || definition.name,
    color: '#4cc9f0',
    type: mode === 'change' || mode === 'yoy' ? 'bar' as const : 'line' as const
  }]
  const currentSentence = stats?.change == null
    ? 'No previous observation is available for a change comparison.'
    : `${definition.shortName} ${stats.change < 0 ? 'fell' : stats.change > 0 ? 'rose' : 'was unchanged'} ${formatValue(
      Math.abs(stats.change),
      changeUnit(definition.unit)
    )} in the latest week.`

  return (
    <div className="space-y-4">
      <PageHeader
        eyebrow={slug === 'gas-storage' ? 'EIA · Weekly natural gas storage' : 'EIA · Weekly petroleum'}
        title={definition.name}
        subtitle={`${definition.sourceCode} · ${definition.description}`}
      />
      {[
        'crude-stocks',
        'gasoline',
        'distillates',
        'spr'
      ].includes(slug) ? <Link
        className="text-sm text-accent-text underline"
        to="/energy/inventories"
      >Compare available regional inventory histories →</Link> : null}
      <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2 rounded-xl border border-edge bg-panel px-4 py-2.5">
        <div className="flex flex-wrap items-center gap-3">
          {signal ? <MovementBadge description={signal} /> : null}
          <AssessmentBadge sourceSeriesId={definition.sourceCode} />
          {stats ? <span className="font-mono text-sm text-foreground">Latest {formatValue(stats.value, definition.unit)}</span> : null}
          {stats?.change != null ? <span className={`font-mono text-sm ${'text-subtle'}`}>{formatValue(
            stats.change,
            changeUnit(definition.unit),
            true
          )} WoW</span> : null}
        </div>
        {stats ? <Freshness meta={data.meta} observationDate={stats.date} /> : null}
      </div>
      {slug === 'gas-storage' && data.meta.status !== 'ok' && <p className="text-sm text-muted">
        {stats ? 'Lower 48 storage refresh incomplete. Showing the last published observations.' : 'Lower 48 storage observations are unavailable.'}
      </p>}
      {stats ? (
        <StatsStrip items={[
          { label: 'Latest', value: formatValue(stats.value, definition.unit), detail: formatDate(stats.date) },
          { label: '1-week change', value: formatValue(stats.change, changeUnit(definition.unit), true) },
          { label: '4-week change', value: formatValue(stats.change4, changeUnit(definition.unit), true) },
          { label: '1-year percentile', value: ordinalPercentile(stats.percentile1y) },
          { label: '5-year percentile', value: ordinalPercentile(stats.percentile5y) },
          { label: 'Historical z-score', value: stats.zscore == null ? 'No data' : `${stats.zscore >= 0 ? '+' : ''}${stats.zscore.toFixed(2)}z` }
        ]} />
      ) : null}
      <section className="rounded-xl border border-edge bg-panel p-3 shadow-panel sm:p-4 lg:p-5">
        <div className="mb-3 flex flex-col justify-between gap-3 xl:flex-row xl:items-center">
          <SegmentedControl value={mode} options={modeOptions} onChange={setMode} label="Chart transform" />
          {mode !== 'seasonality' ? <RangeControl value={range} onChange={setRange} /> : null}
        </div>
        <TimeSeriesChart
          data={chartData}
          series={chartSeries}
          unit={chartUnit}
          zeroLine={mode === 'change' || mode === 'yoy' || mode === 'zscore'}
          showBrush={range === 'All' && mode !== 'seasonality'}
          xLabelMode={mode === 'seasonality' ? 'category' : 'date'}
        />
        {inventoryActions(slug).length ? <div className="mt-2"><ResearchActions context={{ chart: 'eia', series: slug }} actions={inventoryActions(slug)} /></div> : null}
      </section>
      {petroleumSection ? <EiaPetroleum section={petroleumSection} country="US" /> : null}
      <SeriesExplanation
        definition={definition}
        signal={signal || undefined}
        current={currentSentence}
        historical={stats?.percentile5y == null ? 'Not enough recent history for a five-year percentile.' : `The latest level is in the ${ordinalPercentile(stats.percentile5y)} of observations from the last five years. Percentile answers: “what share of observations were below this value?”`}
      />
      <section className="rounded-xl border border-edge bg-panel p-5">
        <h2 className="text-xs font-bold uppercase tracking-[0.16em] text-muted">Related charts</h2>
        <div className="mt-3 flex flex-wrap gap-2">
          {(related[datasetId] || [['Supply / demand monitor', '/eia/supply-demand'], ['Commercial crude stocks', '/eia/crude-stocks']]).map(([label, to]) => (
            <Link
              key={to}
              to={to}
              className="rounded-md border border-edge bg-ink/40 px-3 py-2 text-xs text-subtle hover:border-line hover:text-white"
            >{label} →</Link>
          ))}
        </div>
      </section>
    </div>
  )
}
