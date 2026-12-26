import { useState } from 'react'
import { Link } from 'react-router-dom'
import { api } from '../lib/api'
import { useApi } from '../hooks/useApi'
import { filterRange, type RangeKey } from '../../shared/lib/stats'
import { formatValue, ordinalPercentile } from '../../shared/lib/format'
import { PageHeader } from '../components/PageHeader'
import { LoadingState, ErrorState, NoData } from '../components/LoadingState'
import { StatsStrip } from '../components/StatsStrip'
import { Freshness } from '../components/Freshness'
import { RangeControl } from '../components/Controls'
import { TimeSeriesChart, type ChartSeries } from '../components/TimeSeriesChart'
import { LABELS } from '../lib/chinaBalance'
import type { TradeMetrics, TradeObservation, TimePoint } from '../../shared/types/data'
import { DataFreshness } from '../components/DataFreshness'

const label = (id: string) => id.replace('CHINA_', '').replaceAll('_', ' ').toLowerCase()
const mt = (value: number | null) => value == null ? 'No data' : `${(value / 1e6).toFixed(3)} Mt`
const pct = (value: number | null) => formatValue(value, '%', true)
const colors = ['#4cc9f0', '#f5b942', '#c4a1ff', '#7ed6a5', '#fa8c99']
const exportKeys = ['DIESEL', 'GASOLINE', 'JET_FUEL'].map((p) => `CHINA_${p}_EXPORTS`)

function TradeStats({ name, stats, daily }: { name: string; stats: TradeMetrics; daily?: TradeMetrics }) {
  return <section className="space-y-3 rounded-xl border border-edge bg-panel p-4">
    <h2 className="text-lg font-semibold capitalize">{name} <span className="text-xs text-muted">· {stats.date.slice(0, 7)}</span></h2>
    <StatsStrip items={[
      { label: 'Monthly quantity', value: mt(stats.current), detail: `Previous: ${mt(stats.previous)}` },
      {
        label: 'Derived daily rate',
        value: daily ? formatValue(
          daily.current,
          'kb/d'
        ) : 'Not converted',
        detail: daily ? `3M mean: ${formatValue(
          daily.average_3m,
          'kb/d'
        )}` : 'Tonnes remain canonical'
      },
      { label: 'MoM · tonnes', value: pct(stats.mom_pct) },
      { label: 'YoY · tonnes', value: pct(stats.yoy_pct) },
      { label: 'Historical percentile', value: ordinalPercentile(stats.historical_percentile) },
      { label: 'Seasonal percentile', value: ordinalPercentile(stats.seasonal_percentile) }
    ]} />
    <p className="text-xs text-muted">3M / 6M / 12M mean: {mt(stats.average_3m)} / {mt(stats.average_6m)} / {mt(stats.average_12m)} · 3M change: {mt(stats.change_3m)} ({pct(stats.change_3m_pct)}) · z-score: {formatValue(
      stats.zscore,
      'z-score'
    )} · {stats.observations} months since {stats.earliest.slice(
      0,
      7
    )}</p>
    {stats.missing_months?.length ? <p className="text-xs text-amber-200">Missing months within this history: {stats.missing_months.map((d) => d.slice(
      0,
      7
    )).join(', ')}. Comparisons requiring these months remain unavailable.</p> : null}
  </section>
}

function TradeChart({ title, points, keys, unit, zero = false }: { title: string; points: TimePoint[]; keys: string[]; unit: string; zero?: boolean }) {
  const series: ChartSeries[] = keys.map((key, i) => ({ key, name: label(key).replace(' kbd', ''), color: colors[i % colors.length] }))
  return <section className="rounded-xl border border-edge bg-panel p-4">
    <h2 className="mb-3 font-semibold">{title} — {unit}</h2><DataFreshness sources={['gacc']} />
    <TimeSeriesChart data={points} series={series} unit={unit} height={330} zeroLine={zero} />
  </section>
}

function ObservationDetails({ row, daily }: { row: TradeObservation; daily: number | null }) {
  const net = row.derivation === 'exports_minus_imports'
  const fromYtd = row.derivation === 'ytd_difference' || row.derivation === 'january_ytd'
  const input = net
    ? `${Number(row.export_value).toLocaleString()} − ${Number(row.import_value).toLocaleString()} tonnes`
    : fromYtd
      ? `${row.original_ytd_value} ${row.original_unit} YTD${row.previous_ytd_tonnes ? ` − ${Number(row.previous_ytd_tonnes).toLocaleString()} prior YTD tonnes` : ''}`
      : `${row.original_value || '—'} ${row.original_unit}`
  return <tr className="border-t border-edge">
    <td className="p-2">{row.period.slice(0, 7)}</td>
    <td className="p-2">{row.value?.toLocaleString()}</td>
    <td className="p-2">{formatValue(daily, 'kb/d')}</td>
    <td className="p-2">{input}</td>
    <td className="p-2">{row.derivation.replaceAll('_', ' ')}</td>
    <td className="p-2">{row.available_date || 'Unknown'}</td>
    <td className="space-x-2 p-2">
      <a className="text-accent-text underline" href={row.source_url} target="_blank" rel="noreferrer">{net ? 'Exports' : 'GACC'} ↗</a>
      {row.import_source_url ? <a className="text-accent-text underline" href={row.import_source_url} target="_blank" rel="noreferrer">Imports ↗</a> : null}
      {fromYtd && row.previous_ytd_source_url ? <a
        className="text-accent-text underline"
        href={row.previous_ytd_source_url}
        target="_blank"
        rel="noreferrer"
      >Previous YTD ↗</a> : null}
    </td>
  </tr>
}

export function ChinaTradePage() {
  const { data, error, loading } = useApi(signal => api.chinaTrade(signal))
  const refinery = useApi(signal => api.jodi('refinery-intake', 'CN', signal))
  const crudeStocks = useApi(signal => api.jodi('inventories', 'CN', signal))
  const [range, setRange] = useState<RangeKey>('All')
  const [unit, setUnit] = useState<'kb/d' | 'metric_tonnes'>('kb/d')
  const [selected, setSelected] = useState('CHINA_CRUDE_OIL_IMPORTS')
  if (loading) return <LoadingState label="Loading official China petroleum trade…" />
  if (error || !data) return <ErrorState message={error || 'No dataset returned'} />
  const stats = data.metrics || {}
  const rawKeys = Object.keys(stats).filter((k) => !k.endsWith('_KBD'))
  const points = filterRange(data.points, range)
  const inventory = data.inventories.metrics?.diesel
  const gasolineInventory = data.inventories.metrics?.gasoline
  const current = stats[selected]
  const observations = selected.endsWith('_NET_EXPORTS') ? data.netObservations : data.observations
  const latest = data.points.at(-1)
  const imports = rawKeys.filter((k) => k.endsWith('_IMPORTS'))
  const net = rawKeys.filter((k) => k.endsWith('_NET_EXPORTS') && !k.includes('CRUDE_OIL'))
  const latestRun = refinery.data?.points.filter((p) => p.value != null).at(-1)
  const latestStock = crudeStocks.data?.points.filter((p) => p.value != null).at(-1)
  const quantityKeys = (keys: string[]) => keys.map((k) => unit === 'kb/d' ? `${k}_KBD` : k).filter((k) => stats[k])
  return <div className="space-y-5">
    <PageHeader
      eyebrow="China · Monthly physical flows"
      title="China Petroleum Trade"
      subtitle="GACC / China Customs · Official tonnes and derived daily barrel rates"
    />
    {latest ? <Freshness meta={data.meta} observationDate={latest.date} /> : null}
    {data.status !== 'ok' ? <p
      role="status"
      className="rounded-xl border border-amber-500/30 p-4 text-sm text-amber-200"
    >
      {data.status === 'cached' ? 'Cached Customs responses were used without a new upstream fetch. Check the observation date and historical coverage.' : `Customs sync ${data.status}. Showing successfully stored observations; history may be incomplete. Run python sync_all.py and inspect the GACC sync report.`}
    </p> : null}
    {!latest ? <NoData label="No GACC observations have been synchronized." /> : null}
    <div className="flex flex-wrap items-center gap-4">
      <RangeControl value={range} onChange={setRange} />
      <label className="text-sm">Chart units <select
        className="ml-2 rounded border border-edge bg-panel p-2"
        value={unit}
        onChange={(e) => setUnit(e.target.value as typeof unit)}
      >
        <option value="kb/d">Derived kb/d</option>
        <option value="metric_tonnes">Tonnes / month</option>
      </select></label>
    </div>
    {stats.CHINA_CRUDE_OIL_IMPORTS ? <TradeStats name="Crude imports" stats={stats.CHINA_CRUDE_OIL_IMPORTS} daily={stats.CHINA_CRUDE_OIL_IMPORTS_KBD} /> : null}
    <TradeChart title="China Crude Imports" points={points} keys={quantityKeys(['CHINA_CRUDE_OIL_IMPORTS'])} unit={unit} />
    <p className="text-sm text-muted">Assess crude imports using the 3M trend, YoY and seasonality. Higher imports can reflect storage accumulation, not higher end-user consumption. <Link
      className="text-accent-text underline"
      to="/jodi/country/CN"
    >Open China’s JODI country view ↗</Link></p>
    <section className="rounded-xl border border-edge bg-panel p-4 text-sm">
      <h2 className="mb-3 font-semibold">JODI China crude balance context (calculated, not measured refinery runs)</h2>
      <DataFreshness sources={['jodi']} />
      <p>{LABELS.jodiIntake}: {latestRun ? `${formatValue(
        latestRun.value,
        'KBD'
      )} in ${latestRun.date.slice(
        0,
        7
      )}` : refinery.loading ? 'Loading…' : refinery.error ? 'Source unavailable' : 'Not reported'}. Crude closing stocks: {latestStock ? `${formatValue(
        latestStock.value,
        'KBBL'
      )} in ${latestStock.date.slice(
        0,
        7
      )}` : crudeStocks.loading ? 'Loading…' : crudeStocks.error ? 'Source unavailable' : 'Not reported for China in the stored JODI dataset'}.</p>
      {latestRun && refinery.data ? <TimeSeriesChart
        data={filterRange(
          refinery.data.points,
          range
        )}
        series={[{
          key: 'value',
          name: LABELS.jodiIntake,
          color: '#7ed6a5'
        }]}
        unit="KBD"
        height={240}
      /> : null}
      <p className="text-xs text-muted">Since 2021 JODI China refinery intake equals crude production + imports − exports within 0.3 kb/d every month: JODI
        derives it from the other flows with no stock change, so it repeats the import and production data and is not
        an independent measure of refinery activity. Measured processing volume comes from NBS; it and the implied
        stock change (a model residual) are in the China Crude Balance drill-down on <Link
        className="text-accent-text underline"
        to="/#international-inventories"
      >Market Pulse</Link>.</p>
    </section>
    <h2 className="text-xl font-semibold">Product exports</h2>
    <DataFreshness sources={['gacc']} />
    {exportKeys.filter((k) => stats[k]).map((key) => <TradeStats key={key} name={label(key)} stats={stats[key]} daily={stats[`${key}_KBD`]} />)}
    <TradeChart title="China Product Exports" points={points} keys={quantityKeys(exportKeys)} unit={unit} />
    <TradeChart title="Product Imports" points={points} keys={imports.filter((k) => !k.includes('CRUDE_OIL'))} unit="metric_tonnes" />
    <TradeChart title="Net Product Trade · exports minus imports" points={points} keys={net} unit="metric_tonnes" zero />
    <p className="text-xs text-muted">Positive net trade means net exports. Net flows require both directions for the same month and product definition.
      Missing imports do not mean zero. Diesel and gasoline imports are historical only (through 2019), so recent net
      exports for these products are unavailable. Historical kerosene and “other fuel oil” are kept separate from
      aviation kerosene and “fuel oils”. Aggregate refined products remain in tonnes.</p>
    <section className="space-y-4 rounded-xl border border-edge bg-panel p-4">
      <h2 className="text-xl font-semibold">China Diesel Balance</h2>
      <DataFreshness sources={['mysteel', 'gacc']} />
      <p className="text-sm">Weekly commercial inventory: {inventory ? `${mt(inventory.current)} as of ${inventory.date} · WoW ${pct(inventory.wow_pct)} · 4W ${pct(inventory.change_4w_pct)}` : 'No data'}. Monthly exports: {stats.CHINA_DIESEL_EXPORTS ? `${mt(stats.CHINA_DIESEL_EXPORTS.current)} in ${stats.CHINA_DIESEL_EXPORTS.date.slice(
        0,
        7
      )}` : 'No data'}.</p>
      {data.inventories.status !== 'ok' ? <p className="text-amber-200">
        {data.inventories.status === 'cached' ? 'Mysteel inventories use cached source responses; no new upstream fetch occurred.' : 'Mysteel sync is incomplete; inventory data may be stale.'}
      </p> : null}
      <TimeSeriesChart
        data={filterRange(
          data.inventories.points,
          range
        )}
        series={[{
          key: 'diesel',
          name: 'Mysteel diesel inventory · weekly',
          color: '#f5b942'
        }]}
        unit="metric_tonnes"
        height={260}
      />
      <TradeChart
        title="GACC diesel trade · monthly"
        points={points}
        keys={[
          'CHINA_DIESEL_EXPORTS',
          'CHINA_DIESEL_IMPORTS',
          'CHINA_DIESEL_NET_EXPORTS'
        ].filter((k) => stats[k])}
        unit="metric_tonnes"
      />
      <p className="text-sm text-muted">Low inventories alongside high exports can suggest domestic tightening or exports that are difficult to sustain. Low
        inventories alongside falling exports can suggest domestic retention and less international diesel supply.
        These are hypotheses to assess with seasonality and refinery activity, not unconditional trading signals.</p>
      <p className="text-sm text-muted">Gasoline inventory: {gasolineInventory ? `${mt(gasolineInventory.current)} on ${gasolineInventory.date} · 4W ${pct(gasolineInventory.change_4w_pct)}` : 'No data'}. <Link
        className="text-accent-text underline"
        to="/china-products"
      >Full Mysteel inventory analysis ↗</Link></p>
      <p className="text-sm text-muted">Diesel imports: {stats.CHINA_DIESEL_IMPORTS ? `${mt(stats.CHINA_DIESEL_IMPORTS.current)} in ${stats.CHINA_DIESEL_IMPORTS.date.slice(
        0,
        7
      )}` : 'Unavailable'}. Net exports: {stats.CHINA_DIESEL_NET_EXPORTS ? `${mt(stats.CHINA_DIESEL_NET_EXPORTS.current)} in ${stats.CHINA_DIESEL_NET_EXPORTS.date.slice(
        0,
        7
      )}` : 'Unavailable'}. These historical values are not estimates for the latest export month.</p>
      <p className="text-xs text-muted">Weekly inventory and monthly trade retain their own dates and frequencies. No interpolation or synthetic observations.</p>
    </section>
    <section className="space-y-4 rounded-xl border border-edge bg-panel p-4">
      <label className="text-sm">Series details <select
        className="ml-2 max-w-full rounded border border-edge bg-panel p-2"
        value={selected}
        onChange={(e) => setSelected(e.target.value)}
      >
        {rawKeys.map((k) => <option
          key={k}
          value={k}
        >
          {label(k)}
        </option>)}
      </select></label>
      {current && latest && current.date < latest.date ? <p className="text-amber-200">This series ends in {current.date.slice(
        0,
        7
      )}; it is not a current-month observation.</p> : null}
      {current ? <TradeStats name={label(selected)} stats={current} daily={stats[`${selected}_KBD`]} /> : null}
      <div className="overflow-x-auto">
        <table className="w-full text-left text-xs">
          <caption className="mb-3 text-left text-muted">Latest 12 observations · reported quantities or explicitly derived flows</caption>
          <thead>
            <tr>
              {[
                'Month',
                'Tonnes',
                'Derived kb/d',
                'Source quantities',
                'Method',
                'Latest input posted',
                'Official sources'
              ].map((v) => <th
                className="p-2"
                key={v}
              >
                {v}
              </th>)}
            </tr>
          </thead>
          <tbody>
        {observations.filter((r) => r.series === selected).sort((a, b) => a.period.localeCompare(b.period)).slice(-12).map((r) => <ObservationDetails
              key={r.period}
              row={r}
              daily={data.points.find((p) => p.date === r.period)?.[`${r.series}_KBD`] as number | null ?? null}
            />)}
      </tbody>
        </table>
      </div>
      <p className="text-xs text-muted">Input dates are the pages’ latest posted publication dates, not a point-in-time revision archive. These observations
        are not suitable for an as-of backtest without historical vintages.</p>
    </section>
    <section className="space-y-3 rounded-xl border border-edge bg-panel p-4 text-sm text-muted">
      <h2 className="font-semibold text-foreground">Interpretation and methodology</h2>
      <p>Higher Chinese product exports add international product supply; falling exports can support product cracks. Interpret
        this alongside domestic inventories, refinery runs and seasonality. Product exports do not generate an
        automatic crude bullish/bearish score, and actual flows do not establish export quotas.</p>
      <p>MoM, YoY and 3M changes require exact calendar comparison months. Rolling averages require every month in the window.
        Historical percentile and z-score use at least 24 earlier observations; seasonal percentile requires three
        earlier same-month observations. Missing values remain missing; rounded official zero quantities remain zero.</p>
      <p>Derived kb/d = tonnes × barrels/tonne ÷ actual days in month ÷ 1,000. <a
        className="text-accent-text underline"
        href="https://unstats.un.org/unsd/energy/yearbook/conversion.htm"
        target="_blank"
        rel="noreferrer"
      >UN approximate factors</a>: crude 7.32; gasoline 8.50; diesel 7.23; jet 7.77; fuel oils 6.91; naphtha 8.74; LPG 11.65 (no LPG series available).
        These are density assumptions, not measured cargo densities.</p>
      <p>GACC reports monthly customs trade across transport modes. Vessel tracking measures seaborne activity on a different
        basis. No partner-level physical breakdown has been verified through the freely accessible tables.</p>
    </section>
  </div>
}
