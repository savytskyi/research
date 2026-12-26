import { useMemo, useState } from 'react'
import { useParams } from 'react-router-dom'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import type { SeriesDefinition } from '../../shared/config/seriesMetadata'
import { currentStats, filterRange, type RangeKey } from '../../shared/lib/stats'
import { compactNumber, ordinalPercentile } from '../../shared/lib/format'
import { LoadingState, ErrorState } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { RangeControl } from '../components/Controls'
import { TimeSeriesChart } from '../components/TimeSeriesChart'
import { StatsStrip } from '../components/StatsStrip'
import { SeriesExplanation } from '../components/SeriesExplanation'
import { OilFundamentalsScore } from '../components/OilFundamentalsScore'
import { LabelBadge } from '../components/SignalBadge'
import type { SeriesMeta, TimePoint } from '../../shared/types/data'

const zSeries = [
  ['eia_us_commercial_crude_stocks_month_end_z60', 'EIA crude stocks z60', '#4cc9f0'],
  ['eia_cushing_crude_stocks_month_end_z60', 'Cushing stocks z60', '#8b5cf6'],
  ['cftc_wti_managed_money_net_month_end_z60', 'WTI managed money z60', '#37d39a'],
  ['ice_brent_managed_money_net_month_end_z60', 'Brent managed money z60', '#f5b942'],
  ['baker_hughes_us_oil_rigs_weekly_avg_z60', 'Oil rigs z60', '#fb7185'],
  ['simple_balance_coverage_gated_kbd_z60', 'Simple balance z60', '#94a3b8']
] as const

const groupPatterns: Array<[string, RegExp]> = [
  ['Inventories', /stocks|cushing|padd/i],
  ['Positioning', /cftc|ice_brent|managed_money|producer|swap/i],
  ['Physical balance', /balance/i],
  ['Production', /production/i],
  ['Demand', /demand|product_supplied|refiner/i],
  ['Rigs', /rig/i],
  ['Price', /brent|wti|usd|return/i]
]

function friendlyFeature(column: string) {
  return column
    .replace(/^eia_/, 'EIA ')
    .replace(/^jodi_/, 'JODI ')
    .replace(/^cftc_/, 'CFTC ')
    .replace(/^ice_/, 'ICE ')
    .replace(/^baker_hughes_/, 'Baker Hughes ')
    .replace(/_/g, ' ')
    .replace(/\bz60\b/i, '60-month z-score')
    .replace(/\bmom\b/i, 'MoM')
    .replace(/\boi\b/i, 'open interest')
    .replace(/\bavg\b/i, 'average')
    .replace(/\b[a-z]/g, (letter) => letter.toUpperCase())
}

/** Build provenance: a retained table must never look like a fresh rebuild. */
function ModelBuildStatus({ meta }: { meta: SeriesMeta }) {
  const failed = meta.failedCollectionSteps ?? []
  const lagging = (meta.inputs ?? []).filter((input) => input.collector_failed_this_run || input.release_state === 'overdue')
  return (
    <div className="flex flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border border-edge bg-panel px-4 py-3 text-xs text-muted">
      <span>Table generated: <strong className="font-medium text-subtle">
        {meta.generatedAt ? new Date(meta.generatedAt).toLocaleString() : 'unknown (build metadata unavailable)'}
      </strong></span>
      {failed.length ? <LabelBadge label={`Built from last good data: ${failed.length} collector(s) failed`} tone="warning" /> : null}
      {lagging.map((input) => <span
        key={input.dataset}
        title={input.collector_failed_this_run ? 'Collector failed in this sync; previous clean file used' : 'A newer release is overdue'}
      >
        <LabelBadge
          label={`${input.dataset}: ${input.collector_failed_this_run ? 'refresh failed' : 'overdue'} (latest ${input.latest_observation ?? 'n/a'})`}
          tone="warning"
        />
      </span>)}
    </div>
  )
}

const BOOKKEEPING = /_(month_complete|obs_count|last_obs_date)$/

/** The latest monthly value of a weekly/daily source can be a month-to-date aggregate. */
function monthToDateNote(meta: SeriesMeta, points: TimePoint[], column: string) {
  const flag = meta.completeness?.[column]
  if (!flag) return null
  const latest = [...points].reverse().find((point) => typeof point[column] === 'number')
  if (!latest || latest[flag] === true) return null
  const base = flag.replace(/_month_complete$/, '')
  const count = latest[`${base}_obs_count`]
  const last = latest[`${base}_last_obs_date`]
  return `${String(latest.date).slice(
    0,
    7
  )} is month-to-date${typeof count === 'number' ? ` (${count} observation${count === 1 ? '' : 's'}` : ''}${last ? ` through ${last}` : ''}${typeof count === 'number' ? ')' : ''}; not comparable with complete months`
}

export function ModelPage() {
  const { view = 'zscores' } = useParams()
  return view === 'features' ? <div className="space-y-5">
    <OilFundamentalsScore />
    <FeatureExplorer />
  </div> : <ZScorePage />
}

function ZScorePage() {
  const loaded = useApi(signal => api.features(signal))
  const [range, setRange] = useState<RangeKey>('10Y')
  if (loaded.loading) return <LoadingState label="Loading existing standardized features…" />
  if (loaded.error || !loaded.data) return <ErrorState message={loaded.error || 'No features returned'} />
  const points = loaded.data.points.map((point) => ({ ...point, value: point[zSeries[0][0]] as number | null }))
  const definition: SeriesDefinition = {
    id: 'z60-features',
    name: 'Existing 60-Month Standardized Features',
    shortName: 'z-score feature',
    source: 'pipeline/03_build_features.py',
    sourceCode: '*_z60',
    unit: 'z-score',
    frequency: 'monthly',
    description: 'Selected monthly series standardized against a rolling 60-observation window with at least 24 observations.',
    whyItMatters: 'Standardization puts different units on a common scale so unusual high/low readings are easy to compare.',
    bullishWhen: 'Direction depends on the underlying series. For example, a high inventory z-score is not interpreted like a high demand z-score.',
    bearishWhen: 'Direction depends on the underlying series; the z-score measures unusualness, not universal bullishness.',
    bullishDirection: 'contextual',
    caveats: 'A rolling z-score changes as its window changes and does not account for every structural regime shift. Missing coverage-gated values remain missing.',
    defaultTransform: 'level',
    supportsSeasonality: false
  }
  return (
    <div className="space-y-5">
      <PageHeader
        sources={[
          'eia_weekly',
          'cftc_cot',
          'pricing',
          'us_macro',
          'jodi',
          'baker_hughes'
        ]}
        eyebrow="Model / Features · Existing outputs"
        title="Standardized Z-Scores"
        subtitle="No model is trained here. This page reads the z60 columns already generated by the Python feature pipeline."
      />
      <ModelBuildStatus meta={loaded.data.meta} />
      <section className="rounded-xl border border-edge bg-panel p-5 shadow-panel">
        <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
          <p className="text-xs text-muted">z = 0 near rolling average · ±1 relatively high/low · ±2 unusually high/low</p>
          <RangeControl
            value={range}
            onChange={setRange}
          />
        </div>
        <TimeSeriesChart
          data={filterRange(
            points,
            range
          )}
          series={zSeries.map(([key, name, color]) => ({
            key,
            name,
            color
          }))}
          unit="z-score"
          zeroLine
          showBrush={range === 'All'}
        />
      </section>
      <SeriesExplanation
        definition={definition}
        current="Read each line relative to zero and interpret its sign through the underlying feature. A +2 crude-stock z-score means unusually high inventories; a +2 managed-money z-score means unusually long positioning and possible crowding."
        historical="The pipeline calculates z60 using only the current and preceding observations, with no future look-ahead."
      />
    </div>
  )
}

function FeatureExplorer() {
  const loaded = useApi(signal => api.features(signal))
  const [range, setRange] = useState<RangeKey>('10Y')
  const [selected, setSelected] = useState('simple_balance_coverage_gated_kbd')
  const columns = useMemo(() => {
    const keys = Object.keys(loaded.data?.points[0] || {}).filter((key) => key !== 'date' && !key.includes('_fwd_') && !BOOKKEEPING.test(key))
    return groupPatterns.map(([group, pattern]) => [group, keys.filter((key) => pattern.test(key))] as const).filter(([, items]) => items.length)
  }, [loaded.data])
  if (loaded.loading) return <LoadingState label="Loading monthly feature table…" />
  if (loaded.error || !loaded.data) return <ErrorState message={loaded.error || 'No features returned'} />
  const available = Object.keys(loaded.data.points[0] || {}).filter((key) => !BOOKKEEPING.test(key))
  const active = available.includes(selected) ? selected : available.find((key) => key !== 'date') || selected
  const partial = monthToDateNote(loaded.data.meta, loaded.data.points, active)
  const points = loaded.data.points.map((point) => ({ date: point.date, value: point[active] as number | null }))
  const stats = currentStats(points)
  const isZ = active.endsWith('_z60') || active.endsWith('_z3y')
  const definition: SeriesDefinition = {
    id: active,
    name: friendlyFeature(active),
    shortName: friendlyFeature(active),
    source: 'data/model/oil_monthly_features.csv',
    sourceCode: active,
    unit: isZ ? 'z-score' : '',
    frequency: 'monthly',
    description: 'An existing column in the repository monthly feature output.',
    whyItMatters: 'This view makes the collector pipeline’s joined and derived research inputs inspectable without building a predictive model.',
    bullishWhen: 'Depends on the underlying physical, positioning, rig, or price series.',
    bearishWhen: 'Depends on the underlying series. No generic direction is imposed.',
    bullishDirection: 'contextual',
    caveats: 'Monthly aggregation can hide weekly or daily volatility. Consult the source report for trading interpretation and coverage metadata.',
    defaultTransform: 'level',
    supportsSeasonality: false
  }
  return (
    <div className="space-y-5">
      <PageHeader
        sources={[
          'eia_weekly',
          'cftc_cot',
          'pricing',
          'us_macro',
          'jodi',
          'baker_hughes'
        ]}
        eyebrow="Model / Features · Existing outputs"
        title="Feature Explorer"
        subtitle="Inspect the real columns generated by data/model/oil_monthly_features.csv. Forward-return target columns are intentionally excluded from this live explorer."
        actions={
        <label className="block text-[10px] font-bold uppercase tracking-wider text-muted">Feature
          <select
              value={active}
              onChange={(event) => setSelected(event.target.value)}
              className="mt-1 block w-80 max-w-full rounded-md border border-edge bg-panel px-3 py-2 text-xs font-medium normal-case tracking-normal text-foreground"
            >
            {columns.map(([group, items]) => <optgroup
                key={group}
                label={group}
              >
                {items.map((column) => <option
                  key={column}
                  value={column}
                >
                  {friendlyFeature(column)}
                </option>)}
              </optgroup>)}
          </select>
        </label>
      }
      />
      <ModelBuildStatus meta={loaded.data.meta} />
      {partial ? <LabelBadge label={partial} tone="warning" /> : null}
      {stats ? <StatsStrip items={[
        { label: 'Latest', value: compactNumber(stats.value, 2) },
        { label: 'MoM change', value: compactNumber(stats.change, 2) },
        { label: '1Y percentile', value: ordinalPercentile(stats.percentile1y) },
        { label: '5Y percentile', value: ordinalPercentile(stats.percentile5y) },
        {
          label: '5Y z-score',
          value: stats.zscore == null ? 'No data' : `${stats.zscore.toFixed(2)}z`
        },
        {
          label: 'Column',
          value: active,
          detail: 'Exact CSV header'
        }
      ]} /> : null}
      <section className="rounded-xl border border-edge bg-panel p-5 shadow-panel">
        <div className="mb-4 flex justify-end">
          <RangeControl
            value={range}
            onChange={setRange}
          />
        </div>
        <TimeSeriesChart
          data={filterRange(
            points,
            range
          )}
          series={[{
            key: 'value',
            name: friendlyFeature(active),
            color: '#4cc9f0'
          }]}
          unit={isZ ? 'z-score' : ''}
          zeroLine
          showBrush={range === 'All'}
        />
      </section>
      <SeriesExplanation
        definition={definition}
        current={stats ? `Latest available monthly value: ${compactNumber(
          stats.value,
          2
        )}. Change from the previous non-missing observation: ${compactNumber(
          stats.change,
          2
        )}.` : 'No usable value for this feature.'}
        historical={stats?.percentile5y == null ? 'Not enough history for context.' : `The latest value is in the ${ordinalPercentile(stats.percentile5y)} of its last five years.`}
      />
    </div>
  )
}
