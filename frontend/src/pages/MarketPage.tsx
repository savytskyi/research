import { useMemo, useState } from 'react'
import { useParams } from 'react-router-dom'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import type { SeriesMeta, TimePoint } from '../../shared/types/data'
import type { SeriesDefinition } from '../../shared/config/seriesMetadata'
import { calendarPercentiles, calendarReturns, currentStats, filterRange, type RangeKey } from '../../shared/lib/stats'
import { formatValue, ordinalPercentile } from '../../shared/lib/format'
import { LoadingState, ErrorState } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { RangeControl, SegmentedControl } from '../components/Controls'
import { TimeSeriesChart } from '../components/TimeSeriesChart'
import { StatsStrip } from '../components/StatsStrip'
import { Freshness } from '../components/Freshness'
import { SeriesExplanation } from '../components/SeriesExplanation'

type MarketMode = 'level' | 'return1m' | 'return3m' | 'return12m' | 'percentile'
const modes: Array<{ value: MarketMode; label: string }> = [
  { value: 'level', label: 'Price / level' }, { value: 'return1m', label: '1M return' },
  { value: 'return3m', label: '3M return' }, { value: 'return12m', label: '12M return' },
  { value: 'percentile', label: 'Rolling percentile' }
]

function derive(points: TimePoint[], mode: MarketMode) {
  if (mode === 'level') return points
  if (mode === 'percentile') return calendarPercentiles(points, 5)
  return calendarReturns(points, mode === 'return1m' ? 1 : mode === 'return3m' ? 3 : 12)
}

export function MarketPage() {
  const { market = 'wti' } = useParams()
  const loaded = useApi(async (signal) => {
    if (market === 'spread') {
      const [brent, wti] = await Promise.all([api.fred('brent_daily', signal), api.fred('wti_daily', signal)])
      const wtiByDate = new Map(wti.points.map((point) => [point.date, point.value]))
      return {
        meta: { ...brent.meta, id: 'brent-wti-spread', sourceCode: 'RBRTE - RWTC', unit: 'USD/barrel' } as SeriesMeta,
        points: brent.points.map((point) => ({
          date: point.date,
          value: typeof point.value === 'number' && typeof wtiByDate.get(point.date) === 'number' ? point.value - (wtiByDate.get(point.date) as number) : null
        }))
      }
    }
    return api.fred(market === 'brent' ? 'brent_daily' : market === 'usd' ? 'broad_usd_index_daily' : market === 'henry-hub' ? 'henry_hub_daily' : 'wti_daily', signal)
  }, [market])
  const [mode, setMode] = useState<MarketMode>('level')
  const [range, setRange] = useState<RangeKey>('5Y')
  const chart = useMemo(() => loaded.data ? filterRange(derive(loaded.data.points, mode), range) : [], [loaded.data, mode, range])

  if (loaded.loading) return <LoadingState label="Loading market history…" />
  if (loaded.error || !loaded.data) return <ErrorState message={loaded.error || 'No market data returned'} />
  const isUsd = market === 'usd'
  const isSpread = market === 'spread'
  const stats = currentStats(loaded.data.points)
  if (market === 'henry-hub') return <MarketView
    name="Henry Hub Natural Gas Spot Price"
    unit="USD/MMBtu"
    meta={loaded.data.meta}
    stats={stats}
    chart={chart}
    mode={mode}
    setMode={setMode}
    range={range}
    setRange={setRange}
    definition={henryHub(loaded.data.meta.sourceCode || 'RNGWHHD')}
  />
  const name = isUsd ? 'Broad U.S. Dollar Index' : isSpread ? 'Brent–WTI Spot Spread' : market === 'brent' ? 'Brent Spot Price' : 'WTI Spot Price'
  const unit = isUsd ? 'index' : 'USD/barrel'
  const definition: SeriesDefinition = {
    id: market,
    name,
    shortName: name,
    source: isUsd ? 'Federal Reserve Board' : 'EIA',
    sourceCode: loaded.data.meta.sourceCode || '',
    unit,
    frequency: 'daily',
    description: isUsd ? 'Nominal broad U.S. dollar index.' : isSpread ? 'Daily Brent spot price minus daily WTI spot price on dates where both are present.' : `${name}, reported as U.S. dollars per barrel.`,
    whyItMatters: isUsd ? 'A stronger dollar is often a headwind for USD-denominated commodities, although that relationship changes across regimes.' : isSpread ? 'The spread summarizes relative seaborne/international versus U.S. crude pricing and logistics.' : 'Price is the market outcome against which physical and positioning data can be compared.',
    bullishWhen: isUsd ? 'A weaker dollar can be a commodity tailwind, but the relationship is not deterministic.' : isSpread ? 'Interpret with crude quality, freight, and regional logistics.' : 'Price rises; this describes realized direction, not a fundamental signal.',
    bearishWhen: isUsd ? 'A stronger dollar can be a commodity headwind, but regimes differ.' : isSpread ? 'Interpret with crude quality, freight, and regional logistics.' : 'Price falls; this describes realized direction, not a fundamental signal.',
    bullishDirection: 'contextual',
    caveats: isUsd ? 'The H.10 series can contain missing non-business days. Relationships with commodities vary through time.' : 'EIA spot series (RWTC/RBRTE, the canonical source; FRED republishes them) skip non-business days. Relationships with fundamentals and the dollar vary through time.',
    defaultTransform: 'level',
    supportsSeasonality: false
  }
  return <MarketView
    name={name}
    unit={unit}
    meta={loaded.data.meta}
    stats={stats}
    chart={chart}
    mode={mode}
    setMode={setMode}
    range={range}
    setRange={setRange}
    definition={definition}
  />
}

function henryHub(sourceCode: string): SeriesDefinition {
  return {
    id: 'henry-hub',
    name: 'Henry Hub Natural Gas Spot Price',
    shortName: 'Henry Hub spot',
    source: 'EIA',
    sourceCode,
    unit: 'USD/MMBtu',
    frequency: 'daily',
    description: 'Daily Henry Hub natural gas spot price in U.S. dollars per million Btu, published by EIA.',
    whyItMatters: 'Henry Hub is the delivery point of NYMEX natural gas futures and the main U.S. gas price benchmark.',
    bullishWhen: 'Price rises; this describes realized direction, not a fundamental signal.',
    bearishWhen: 'Price falls; this describes realized direction, not a fundamental signal.',
    bullishDirection: 'contextual',
    caveats: 'A physical spot assessment, not a futures settlement: it skips non-business days and can spike on pipeline or weather events. Futures and forward curves are not collected yet.',
    defaultTransform: 'level',
    supportsSeasonality: false
  }
}

function MarketView({ name, unit, meta, stats, chart, mode, setMode, range, setRange, definition }: {
  name: string; unit: string; meta: SeriesMeta; stats: ReturnType<typeof currentStats>; chart: TimePoint[]
  mode: MarketMode; setMode: (mode: MarketMode) => void; range: RangeKey; setRange: (range: RangeKey) => void; definition: SeriesDefinition
}) {
  return (
    <div className="space-y-4">
      <PageHeader eyebrow={`Markets · ${meta.sourceShort} daily`} title={name} subtitle={`${meta.sourceCode} · Market context, returns, and rolling percentile.`} />
      {stats ? <div className="rounded-xl border border-edge bg-panel px-4 py-2.5"><Freshness meta={meta} observationDate={stats.date} /></div> : null}
      {stats ? <StatsStrip items={[
        { label: 'Latest', value: formatValue(stats.value, unit) },
        { label: 'Daily change', value: formatValue(stats.change, unit, true) },
        {
          label: 'Daily % change',
          value: stats.percentChange == null ? 'No data' : `${stats.percentChange >= 0 ? '+' : ''}${stats.percentChange.toFixed(2)}%`
        },
        { label: '1Y percentile', value: ordinalPercentile(stats.percentile1y) },
        { label: '5Y percentile', value: ordinalPercentile(stats.percentile5y) },
        { label: '5Y z-score', value: stats.zscore == null ? 'No data' : `${stats.zscore >= 0 ? '+' : ''}${stats.zscore.toFixed(2)}z` }
      ]} /> : null}
      <section className="rounded-xl border border-edge bg-panel p-3 shadow-panel sm:p-4 lg:p-5">
        <div className="mb-3 flex flex-col justify-between gap-3 xl:flex-row xl:items-center">
          <SegmentedControl
            value={mode}
            options={modes}
            onChange={setMode}
            label="Market transform"
          />
          <RangeControl
            value={range}
            onChange={setRange}
          />
        </div>
        <TimeSeriesChart
          data={chart}
          series={[{
            key: 'value',
            name: modes.find((item) => item.value === mode)?.label || name,
            color: '#4cc9f0',
            type: mode.startsWith('return') ? 'area' : 'line'
          }]}
          unit={mode === 'percentile' ? 'percentile' : mode.startsWith('return') ? '%' : unit}
          zeroLine={mode.startsWith('return')}
          showBrush={range === 'All'}
        />
      </section>
      <SeriesExplanation
        definition={definition}
        current={stats ? `${name} is ${formatValue(
          stats.value,
          unit
        )}, a latest daily change of ${formatValue(
          stats.change,
          unit,
          true
        )}.` : 'No current reading.'}
        historical={stats?.percentile5y == null ? 'No five-year percentile.' : `Current level is in the ${ordinalPercentile(stats.percentile5y)} of the last five years.`}
      />
    </div>
  )
}
