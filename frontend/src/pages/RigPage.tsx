import { useMemo, useState } from 'react'
import { useParams } from 'react-router-dom'
import { api } from '../lib/api'
import { rigChange, rigChartPoints } from '../lib/drilling'
import { useApi } from '../hooks/useApi'
import type { RigPoint, TimePoint } from '../../shared/types/data'
import type { SeriesDefinition } from '../../shared/config/seriesMetadata'
import { currentStats, filterRange, percentile, transformSeries, type RangeKey } from '../../shared/lib/stats'
import { formatValue, ordinalPercentile } from '../../shared/lib/format'
import { describeSeries } from '../lib/signals'
import { LoadingState, ErrorState } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { RangeControl, SegmentedControl } from '../components/Controls'
import { TimeSeriesChart, type ChartSeries } from '../components/TimeSeriesChart'
import { StatsStrip } from '../components/StatsStrip'
import { Freshness } from '../components/Freshness'
import { MovementBadge } from '../components/SignalBadge'
import { SeriesExplanation } from '../components/SeriesExplanation'

type RigMode = 'level' | 'change' | 'yoy' | 'average13' | 'percentile'
const modes: Array<{ value: RigMode; label: string }> = [
  { value: 'level', label: 'Absolute' }, { value: 'change', label: 'Weekly change' },
  { value: 'yoy', label: 'YoY change' }, { value: 'average13', label: '13-week average' },
  { value: 'percentile', label: '52-week percentile' }
]

function alignProduction(points: RigPoint[], production: TimePoint[] | null) {
  const byDate = new Map((production || []).map((point) => [point.date, point.value]))
  return points.map((point) => ({ ...point, production: byDate.get(point.date) ?? null }))
}

export function RigPage() {
  const { type = 'oil' } = useParams()
  const key = type === 'gas' ? 'gas' : type === 'total' ? 'total' : 'oil'
  const loaded = useApi(signal => api.rigs(signal))
  const production = useApi(signal => api.eia('us_crude_production_weekly', signal))
  const [mode, setMode] = useState<RigMode>('level')
  const [range, setRange] = useState<RangeKey>('5Y')
  const [showProduction, setShowProduction] = useState(false)

  const base = useMemo(
    () => loaded.data ? alignProduction(
      loaded.data.points,
      production.data?.points || null
    ).map((point) => ({
      ...point,
      value: point[key]
    })) : [],
    [
      loaded.data,
      production.data,
      key
    ]
  )
  const stats = useMemo(() => currentStats(base), [base])

  if (loaded.loading) return <LoadingState label="Loading weekly rig counts…" />
  if (loaded.error || !loaded.data) return <ErrorState message={loaded.error || 'No rig data returned'} />

  const name = key === 'oil' ? 'U.S. Oil Rig Count' : key === 'gas' ? 'U.S. Gas Rig Count' : 'U.S. Total Rig Count'
  const definition: SeriesDefinition = {
    id: `${key}-rigs`,
    name,
    shortName: `${key} rigs`,
    source: 'Baker Hughes (historical data via AOGR)',
    sourceCode: `${key}_rigs`,
    unit: 'rigs',
    frequency: 'weekly',
    description: `Weekly active U.S. ${key === 'total' ? 'total' : key} rotary rig count.`,
    whyItMatters: key === 'oil' ? 'Oil rigs are a slow, leading indicator of future U.S. supply capacity rather than an immediate production measure.' : 'Rig activity gives medium-term context on drilling capacity and producer response.',
    bullishWhen: key === 'oil' ? 'Oil rigs decline persistently, suggesting future supply capacity is contracting.' : 'Interpret alongside the relevant commodity and production response.',
    bearishWhen: key === 'oil' ? 'Oil rigs rise persistently, suggesting future supply capacity is expanding.' : 'Interpret alongside the relevant commodity and production response.',
    bullishDirection: key === 'oil' ? 'lower' : 'contextual',
    caveats: 'Rig productivity, drilled-but-uncompleted wells, service intensity, basin mix, and completion activity mean rig changes do not translate one-for-one into current production.',
    defaultTransform: 'level',
    supportsSeasonality: false
  }
  const signal = describeSeries(base, definition)
  const overlayRequested = showProduction && mode === 'level' && key === 'oil'
  const overlayReady = overlayRequested && !production.loading && !production.error && !!production.data?.meta.unit && base.some(p => p.production != null)
  const transformed = mode === 'change' || mode === 'yoy'
    ? base.map((point, index) => ({ ...point, value: rigChange(base.slice(0, index + 1), mode === 'change' ? 'week' : 12) }))
    : mode === 'percentile'
    ? base.map((point, index) => {
      const history = base.slice(Math.max(0, index - 51), index + 1).map((item) => item.value).filter((value): value is number => typeof value === 'number')
      return { ...point, value: history.length >= 26 && typeof point.value === 'number' ? percentile(point.value, history) : null }
    })
    : transformSeries(base, mode, 'weekly')
  const chartData = filterRange(transformed.map((point, index) => ({ ...point, production: mode === 'level' ? base[index]?.production ?? null : null })), range)
  const series: ChartSeries[] = [
    {
      key: 'value',
      name: modes.find((item) => item.value === mode)?.label || name,
      color: '#4cc9f0',
      type: mode === 'change' || mode === 'yoy' ? 'bar' : 'line'
    },
    ...(overlayReady ? [{ key: 'production', name: 'U.S. crude production', color: '#f5b942', yAxisId: 'right' as const }] : [])
  ]

  return (
    <div className="space-y-4">
      <PageHeader
        eyebrow="Baker Hughes · Weekly"
        title={name}
        subtitle="A medium-term capacity signal. Rig counts are not an immediate production measure."
      />
      {stats ? <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-2 rounded-xl border border-edge bg-panel px-4 py-2.5">
        <div className="flex items-center gap-3">
          <MovementBadge description={signal} />
          <span className="font-mono text-sm">Latest {formatValue(
            stats.value,
            'rigs'
          )}</span>
        </div>
        <Freshness
          meta={loaded.data.meta}
          observationDate={stats.date}
        />
      </div> : null}
      {stats ? <StatsStrip items={[
        { label: 'Latest', value: formatValue(stats.value, 'rigs') },
        { label: 'Weekly change', value: formatValue(rigChange(base, 'week'), 'rigs', true) },
        { label: '13-week context', value: mode === 'average13' ? 'Shown' : 'Select chart view' },
        { label: '1Y percentile', value: ordinalPercentile(stats.percentile1y) },
        { label: '5Y percentile', value: ordinalPercentile(stats.percentile5y) },
        { label: '5Y z-score', value: stats.zscore == null ? 'No data' : `${stats.zscore >= 0 ? '+' : ''}${stats.zscore.toFixed(2)}z` }
      ]} /> : null}
      <section className="rounded-xl border border-edge bg-panel p-3 shadow-panel sm:p-4 lg:p-5">
        <div className="mb-3 flex flex-col justify-between gap-3 xl:flex-row xl:items-center">
          <div className="flex flex-wrap items-center gap-3">
            <SegmentedControl
              value={mode}
              options={modes}
              onChange={setMode}
              label="Rig chart transform"
            />
            {key === 'oil' ? <label className="flex items-center gap-2 text-xs text-muted"><input
              type="checkbox"
              checked={showProduction}
              onChange={(event) => setShowProduction(event.target.checked)}
            /> Production overlay</label> : null}
          </div>
          <RangeControl
            value={range}
            onChange={setRange}
          />
        </div>
        {overlayRequested && production.loading ? <LoadingState label="Loading production overlay…" /> : overlayRequested && production.error ? <ErrorState message={`Production unavailable: ${production.error}`} /> : overlayRequested && !overlayReady ? <p className="text-xs text-muted">No production observations overlap the rig history.</p> : null}
        <TimeSeriesChart
          data={rigChartPoints(chartData)}
          series={series}
          unit={mode === 'percentile' ? 'percentile' : 'rigs'}
          rightUnit={overlayReady ? production.data?.meta.unit : undefined}
          zeroLine={mode === 'change' || mode === 'yoy'}
          showBrush={range === 'All'}
        />
      </section>
      <SeriesExplanation
        definition={definition}
        signal={signal}
        current={stats ? `${name} ${stats.change != null && stats.change < 0 ? 'fell' : stats.change != null && stats.change > 0 ? 'rose' : 'was unchanged'} by ${formatValue(
          Math.abs(stats.change ?? 0),
          'rigs'
        )} in the latest report.` : 'No current reading.'}
        historical={stats?.percentile1y == null ? 'No one-year percentile.' : `The current count is in the ${ordinalPercentile(stats.percentile1y)} of the last 52 weeks.`}
      />
    </div>
  )
}
