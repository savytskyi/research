import { useState } from 'react'
import { inventoryContext } from '../../shared/lib/inventorySnapshot'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { filterRange, type RangeKey } from '../../shared/lib/stats'
import { formatDate, formatValue, ordinalPercentile } from '../../shared/lib/format'
import { PageHeader } from '../components/PageHeader'
import { LoadingState, ErrorState, NoData } from '../components/LoadingState'
import { StatsStrip } from '../components/StatsStrip'
import { Freshness } from '../components/Freshness'
import { RangeControl } from '../components/Controls'
import { TimeSeriesChart } from '../components/TimeSeriesChart'
import type { InventoryMetrics } from '../../shared/types/data'
import { DataFreshness } from '../components/DataFreshness'

const tonnes = (value: number | null) => formatValue(value, 'metric_tonnes')
const percent = (value: number | null) => formatValue(value, '%', true)

function ProductStats({ name, stats }: { name: string; stats: InventoryMetrics }) {
  return <section className="space-y-3 rounded-xl border border-edge bg-panel p-4 lg:p-5">
    <h2 className="text-lg font-semibold">{name}</h2>
    <StatsStrip items={[
      { label: 'Current', value: tonnes(stats.current), detail: formatDate(stats.date) },
      { label: 'WoW', value: percent(stats.wow_pct), detail: `${formatValue(stats.wow_change, 'metric_tonnes', true)} change` },
      { label: '4W', value: percent(stats.change_4w_pct) },
      { label: 'YoY', value: percent(stats.yoy_pct) },
      {
        label: 'Historical percentile',
        value: ordinalPercentile(stats.historical_percentile),
        detail: `${stats.observations} observations since ${stats.earliest}`
      },
      { label: 'Historical z-score', value: formatValue(stats.zscore, 'z-score', true) }
    ]} />
    <dl className="grid gap-3 text-xs text-muted sm:grid-cols-2 lg:grid-cols-4">
      <div><dt>5-year percentile</dt><dd className="mt-1 text-foreground">{ordinalPercentile(stats.percentile_5y)}</dd></div>
      <div><dt>10-year percentile</dt><dd className="mt-1 text-foreground">{ordinalPercentile(stats.percentile_10y)}</dd></div>
      <div>
        <dt>Seasonal average · same ISO week</dt>
        <dd className="mt-1 text-foreground">{tonnes(stats.seasonal_average)} · {stats.seasonal_years} prior years</dd>
      </div>
      <div>
        <dt>Deviation from seasonal average</dt>
        <dd className="mt-1 text-foreground">{formatValue(
          stats.seasonal_deviation,
          'metric_tonnes',
          true
        )} ({percent(stats.seasonal_deviation_pct)})</dd>
      </div>
    </dl>
  </section>
}

export function ChinaProductsPage() {
  const { data, error, loading } = useApi(signal => api.chinaProducts(signal))
  const [range, setRange] = useState<RangeKey>('All')
  if (loading) return <LoadingState label="Loading China product inventories…" />
  if (error || !data) return <ErrorState message={error || 'No dataset returned'} />
  const stats = data.metrics
  const latest = data.points.at(-1)
  const syncMessage = data.status === 'cached'
    ? 'Cached source responses were used. No new upstream fetch occurred; check the observation date before using these inventories.'
    : data.status === 'not_synced'
      ? 'No Mysteel sync has completed yet. Run python sync_all.py.'
      : data.status === 'partial'
        ? 'Recent weeks are complete; some older archive articles could not be parsed, so historical coverage has gaps.'
        : 'The last Mysteel sync was incomplete. Displayed observations are the last successfully stored data; archive coverage may be incomplete.'
  return <div className="space-y-5">
    <PageHeader eyebrow="China · Weekly commercial stocks" title="China Product Inventories"
      subtitle="Source: Mysteel / Longzhong (隆众资讯) · Gasoline and diesel · Metric tonnes" />
    {latest ? <Freshness meta={data.meta} observationDate={latest.date} /> : null}
    {data.status !== 'ok' ? <p role="status" className="rounded-xl border border-amber-500/30 p-4 text-sm text-amber-200">{syncMessage}</p> : null}
    {!latest ? <NoData label="No publicly parsed inventory observations are available yet." /> : null}
    {stats?.gasoline ? <ProductStats name="Gasoline" stats={stats.gasoline} /> : null}
    {stats?.diesel ? <ProductStats name="Diesel" stats={stats.diesel} /> : null}
    {stats?.combined ? <div className="rounded-xl border border-edge bg-panel p-4 text-sm"><strong>Combined gasoline + diesel:</strong> {tonnes(stats.combined.current)} · WoW {percent(stats.combined.wow_pct)} · Sum of same-date commercial inventories</div> : null}
    <section className="rounded-xl border border-edge bg-panel p-4 lg:p-5">
      <div className="mb-4 flex flex-wrap items-center justify-between gap-3">
        <h2 className="font-semibold">Commercial inventory history</h2><DataFreshness sources={['mysteel']} />
        <RangeControl value={range} onChange={setRange} />
      </div>
      <TimeSeriesChart data={filterRange(data.points, range)} unit="metric_tonnes" showBrush={range === 'All'}
        series={[{ key: 'gasoline', name: 'Gasoline', color: '#4cc9f0' }, { key: 'diesel', name: 'Diesel', color: '#f5b942' }]} />
      <p className="mt-3 text-xs text-muted">Source: Mysteel / Longzhong. Chart rendered from stored numerical observations. Public archive coverage is not guaranteed complete.</p>
    </section>
    <section className="space-y-3 rounded-xl border border-edge bg-panel p-5 text-sm text-muted">
      <h2 className="font-semibold text-foreground">Product-market context</h2>
      <DataFreshness sources={['mysteel']} />
      <p>{inventoryContext(data)}</p>
      <p>WoW and 4W compare observations exactly 7 and 28 days apart; YoY compares 52 weeks. Missing comparison dates return
        “No data”. Percentiles and z-scores require at least 48 observations spanning 51 weeks. Five- and ten-year
        percentiles require those history lengths. Seasonal averages require at least two prior same-week observations within five years.</p>
      <p>The survey covers sales-company depots, social traders and independent-refinery stocks. Sample composition can change
        over time; these are commercial product inventories, not strategic stocks or total Chinese oil stocks.</p>
      {latest?.sourceUrl ? <a
        className="inline-block text-accent-text underline"
        href={String(latest.sourceUrl)}
        target="_blank"
        rel="noreferrer"
      >Latest source article ↗</a> : null}
    </section>
  </div>
}
