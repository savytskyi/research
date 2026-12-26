import { useState } from 'react'
import { useSearchParams } from 'react-router-dom'
import { useApi } from '../hooks/useApi'
import { withBase } from '../lib/basePath'
import { LoadingState, ErrorState } from '../components/LoadingState'
import { PageHeader } from '../components/PageHeader'
import { RangeControl, SegmentedControl } from '../components/Controls'
import { TimeSeriesChart } from '../components/TimeSeriesChart'
import { filterRange, type RangeKey } from '../../shared/lib/stats'
import type { PricingIndex, PricingHistory, PricingCurve } from '../types/pricing'
import { ContractMarkets } from '../components/ContractMarkets'
import { DataFreshness } from '../components/DataFreshness'
import { DieselCrack } from '../components/DieselCrack'
import { fetchJson } from '../lib/http.ts'

async function load<T>(query = '', signal?: AbortSignal): Promise<T> {
  return fetchJson<T>(`/api/pricing${query}`, { signal, cache: 'no-store', failure: 'Pricing data unavailable' })
}
const panel = 'rounded-xl border border-edge bg-panel p-5 space-y-4'
const selectStyle = 'min-w-0 max-w-full rounded border border-edge bg-ink p-2 text-sm'

function History({ index }: { index: PricingIndex }) {
  const [searchParams] = useSearchParams()
  const requested = searchParams.get('series')
  const [manualId, setId] = useState<string | null>(null)
  const fallback = index.series.some(row => row.id === 'contract_cl1_cl2' && row.status !== 'unavailable') ? 'contract_cl1_cl2' : 'wti_m1_m2'
  const id = manualId || (index.series.some(row => row.id === requested) ? requested! : fallback)
  const groups = [
    { label: 'Listed contracts (current source, daily settlements)', rows: index.series.filter(row => row.basis === 'listed_contract') },
    { label: 'Listed contracts (IBKR historical daily bar close)', rows: index.series.filter(row => row.basis === 'historical_bar') },
    { label: 'EIA spot and spot cracks', rows: index.series.filter(row => !['listed_contract', 'historical_bar'].includes(row.basis ?? '') && !row.archival) },
    { label: 'EIA archival rolling ranks (ended ' + index.archivalCutoff + ')', rows: index.series.filter(row => row.archival) },
  ].filter(group => group.rows.length)
  const [range, setRange] = useState<RangeKey>('5Y')
  const [mode, setMode] = useState<'history' | 'seasonality' | 'percentile'>('history')
  const loaded = useApi(signal => load<PricingHistory>(`?series=${encodeURIComponent(id)}`, signal), [id])
  const item = loaded.data
  const points = !item ? [] : mode === 'seasonality' ? item.seasonality : filterRange(
    item.points.map(point => ({ date: point.date, percentile5y: point.percentile5y, value: mode === 'percentile' ? point.percentile5y : point.value })), range)
  return <section className={panel}>
    <h2 className="font-semibold">Price and spread history</h2><DataFreshness sources={['pricing']} />
    <select aria-label="Pricing series" className={selectStyle} value={id} onChange={event => setId(event.target.value)}>
      {groups.map(group => <optgroup
        key={group.label}
        label={group.label}
      >
        {group.rows.map(series => <option
          key={series.id}
          value={series.id}
        >{series.name} · {series.status}</option>)}
      </optgroup>)}
    </select>
    <div className="flex flex-wrap gap-3 justify-between">
      <SegmentedControl value={mode} onChange={setMode} label="Pricing view" options={[
        { value: 'history', label: 'History' }, { value: 'seasonality', label: 'Monthly seasonality' }, { value: 'percentile', label: '5Y percentile' }
      ]} />
      {mode !== 'seasonality' && <RangeControl value={range} onChange={setRange} />}
    </div>
    {loaded.loading ? <LoadingState /> : loaded.error ? <ErrorState message={loaded.error} /> : item && <>
      <p className="text-sm text-muted">{item.status.toUpperCase()} · Latest observation: {item.latestDate || 'Unavailable'} · {item.unit}
        {item.sourceUrl && <> · <a className="underline" href={item.sourceUrl}>EIA · {item.sourceCode}</a></>}</p>
      {item.formula && <p className="text-sm text-muted">{item.formula}</p>}
      {item.archival && <p className="text-amber-300 text-sm">Archival rolling ranks through April 5, 2024. Roll dates are not verified. Cross-product cracks are equal-rank
        proxies. Not joined to current listed-contract series.</p>}
      {item.basis === 'listed_contract' && <p className="text-sm text-muted">{item.note} Contracts on the latest date: {item.points.at(-1)?.legs?.join(' / ') || 'unavailable'}.</p>}
      <TimeSeriesChart
        data={points}
        unit={mode === 'percentile' ? 'percentile' : item.unit}
        tickDigits={item.unit === 'USD/gallon' && mode !== 'percentile' ? 3 : 1}
        zeroLine={mode !== 'percentile'}
        lineType="linear"
        xLabelMode={mode === 'seasonality' ? 'category' : 'date'}
        series={[
        { key: 'value', name: mode === 'seasonality' ? 'Monthly mean' : mode === 'percentile' ? 'Trailing percentile' : item.name, color: '#4cc9f0' },
        ...(mode === 'seasonality' ? [
            {
              key: 'p10',
              name: 'Monthly p10',
              color: '#fbbf24',
              dashed: true
            },
            {
              key: 'p90',
              name: 'Monthly p90',
              color: '#a78bfa',
              dashed: true
            }
          ] : [])
      ]}
        showBrush={range === 'All' && mode !== 'seasonality'}
      />
      <p className="text-xs text-muted">{mode === 'seasonality' ? index.seasonalityNote : index.percentileNote}</p>
      {mode === 'seasonality' && <p className="text-xs text-muted">Samples per month: {item.seasonality.map(row => `${row.date}: ${row.count}`).join(' · ')}</p>}
    </>}
  </section>
}

function Curves({ archivalCutoff }: { archivalCutoff: string }) {
  const [product, setProduct] = useState('wti')
  const [date, setDate] = useState('')
  const loaded = useApi(signal => load<PricingCurve>(`?curve=${product}`, signal), [product])
  const curve = loaded.data?.curves.find(row => row.date === date) || loaded.data?.curves.at(-1)
  const contracts = curve?.contracts || []
  const spread = contracts[0]?.value != null && contracts[1]?.value != null ? contracts[0].value - contracts[1].value : null
  return <section className={panel}>
    <h2 className="font-semibold">EIA archival futures ranks (historical only, ended {archivalCutoff})</h2><DataFreshness sources={['pricing']} />
    <div className="flex flex-wrap gap-3">
      <select aria-label="Curve product" className={selectStyle} value={product} onChange={event => {
        setProduct(event.target.value)
        setDate('')
      }}>
        <option value="wti">WTI</option><option value="rbob">RBOB</option><option value="ulsd">ULSD (May 2013 deliveries onward)</option>
      </select>
      {!loaded.loading && loaded.data && <select
        aria-label="Historical curve date"
        className={selectStyle}
        value={curve?.date || ''}
        onChange={event => setDate(event.target.value)}
      >
        {[...loaded.data.curves].reverse().map(row => <option key={row.date}>{row.date}</option>)}
      </select>}
    </div>
    {loaded.loading ? <LoadingState /> : loaded.error ? <ErrorState message={loaded.error} /> : loaded.data && <>
      <p className="text-sm text-amber-300">{loaded.data.status.toUpperCase()} · {curve?.date || 'No observations'} · {loaded.data.unit} · M1−M2 <span
        className="text-muted"
        title="EIA archival ranks: M1 = EIA Contract 1 (the prompt rank, the M+0 / CL1 position); symbols are not verified"
      >(EIA ranks; M1 = prompt = M+0 / CL1 position)</span>: {spread == null ? 'Unavailable' : Math.abs(spread) < 1e-9 ? 'Flat' : spread > 0 ? 'Backwardation' : 'Contango'} (front pair only) · {contracts.filter(row => row.value != null).length}/4 ranks available</p>
      <TimeSeriesChart
        data={contracts.map(row => ({
          date: `M${row.rank}`,
          value: row.value
        }))}
        unit={loaded.data.unit}
        tickDigits={product === 'wti' ? 2 : 3}
        xLabelMode="category"
        lineType="linear"
        showDots
        series={[{
          key: 'value',
          name: `${product.toUpperCase()} archival · ${curve?.date || ''}`,
          color: '#4cc9f0'
        }]}
      />
      <div className="overflow-x-auto">
        <table className="w-full text-left text-xs">
          <thead>
            <tr>
              <th>Rank</th>
              <th>Price ({loaded.data.unit})</th>
              <th>Delivery month</th>
              <th>Identity basis</th>
              <th>Rollover date</th>
              <th>EIA series</th>
            </tr>
          </thead>
        <tbody>
            {contracts.map(row => <tr key={row.rank}>
              <td>M{row.rank}</td>
              <td>
                {row.value?.toFixed(product === 'wti' ? 2 : 3) ?? 'Unavailable'}
              </td>
              <td>
                {row.deliveryMonth || 'Unknown'}
              </td>
              <td>
                {row.identityQuality === 'definition_inferred' ? 'EIA definition inferred; symbol unverified' : 'Rank only; symbol unknown'}
              </td>
              <td>
                {row.rolloverDate || 'Unknown'}
              </td>
              <td>
                {row.sourceCode}
              </td>
            </tr>)}
          </tbody>
        </table>
      </div>
    </>}
  </section>
}

export function PricingPage() {
  const loaded = useApi(signal => load<PricingIndex>(undefined, signal))
  if (loaded.loading) return <LoadingState label="Loading pricing datasets…" />
  if (loaded.error || !loaded.data) return <ErrorState message={loaded.error || 'Pricing unavailable'} />
  const index = loaded.data
  return <div className="space-y-5">
    <PageHeader
      sources={[
        'pricing',
        'ibkr_futures',
        'ibkr_futures_history'
      ]}
      eyebrow="Markets · Listed futures and EIA daily"
      title="Oil pricing and spreads"
      subtitle={`Prepared ${index.generatedAt} · Freshness assessed ${index.freshnessAsOf || index.asOf}`}
    />
    <ContractMarkets />
    <DieselCrack />
    <section className={panel}>
      <p className="font-semibold">EIA spot prices and archival rolling ranks</p>
      <p className="text-sm">EIA futures end {index.archivalCutoff} and are kept for historical analysis only. They are continuous rank series, not tradable contracts, and are never
        concatenated with the current listed-contract curves above. Spot observations update separately.</p>
      <p className="text-sm text-muted">Dated monthly WTI settlement averages are available in <a
        className="underline"
        href={withBase('/eia/global-balance')}
      >Global Oil Balance &amp; Forecasts</a>; these are monthly market context, not live quotes.</p>
      <p className="text-sm text-muted">{index.identityNote}</p>
      {index.unavailable.map(note => <p className="text-sm text-muted" key={note}>{note}</p>)}
      {index.collectionMode === 'not_polled' && <p className="text-amber-300 text-sm">Prepared from existing files; source refresh was not attempted.</p>}
      {index.health?.lastCollection?.finishedAt && <p className="text-xs text-muted">Last source poll: {index.health.lastCollection.finishedAt} · {index.health.lastCollection.status}</p>}
      {index.health?.status === 'failed' && <p className="text-amber-300 text-sm">Latest pricing preparation failed: {index.health.error}. Last prepared history is shown.</p>}
      {index.failures.length > 0 && <details className="text-amber-300 text-sm">
        <summary>{index.failures.length} refresh failures; retained history is shown</summary>
        {index.failures.map(failure => <p key={failure.series}>{failure.series}: {failure.error}</p>)}
      </details>}
    </section>
    <History index={index} />
    <Curves archivalCutoff={index.archivalCutoff} />
    <section className={panel}>
      <h2 className="font-semibold">Calculation assumptions</h2>
      <p className="text-sm text-muted">
        {index.assumptions}
      </p>
      <p className="text-xs text-muted">Same observation date required for all legs; missing values are not filled. Current means a spot observation within 10
        calendar days of the freshness assessment, not an intraday quote. ULSD analytics exclude delivery months
        before May 2013; original heating-oil history remains preserved.</p>
    </section>
  </div>
}
