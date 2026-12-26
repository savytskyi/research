import { useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { LoadingState } from '../../components/LoadingState.tsx'
import { PageHeader } from '../../components/PageHeader.tsx'
import { ResearchActions } from '../../components/ResearchActions.tsx'
import { ResearchChart } from '../../components/ResearchChart.tsx'
import { field, link, panel } from '../../components/ResearchControls.ts'
import type { SeriesDataset } from '@savytskyi/charts/core/types'
import { useApi } from '../../hooks/useApi.ts'
import { methodName, optionsResearch, percent, providerName, rankingWindow, seriesKey, seriesName, words, type InstrumentVolatility } from '../../lib/optionsResearch.ts'

function dataset(title: string, points: [string, number | null][], source: string, unit: string, trading: boolean, scale = 1): SeriesDataset {
  return {
    kind: 'series',
    meta: { id: title, title, source, unit, frequency: 'daily', timeBasis: 'period', calendar: trading ? 'trading' : 'continuous' },
    time: points.map(point => Date.parse(point[0])),
    value: points.map(point => point[1] == null ? null : point[1] * scale)
  }
}

function InstrumentHistory({ data }: { data: InstrumentVolatility }) {
  const [selected, setSelected] = useState('')
  const primary = data.primary && seriesKey(data.primary)
  const item = data.series.find(row => seriesKey(row.summary.series) === (selected || primary)) ?? data.series[0]
  const summary = item?.summary
  const implied = summary?.series.kind !== 'realized'
  const trading = data.instrument.kind !== 'crypto'
  const name = summary ? seriesName(summary.series) : ''
  const price = data.price_source
  const rvSource = data.realized_source
  const collectionStatus = data.instrument.collection_status
  const ivHistory = item && dataset(
    implied ? (summary.series.kind === 'volatility_index' ? 'Volatility index' : 'Implied volatility') : 'Selected historical RV',
    item.points.map(([date, value]) => [date, value]), name, '%', trading, 100
  )
  const rvHistory = rvSource && dataset('Realized volatility · 30 sessions', data.realized,
    'method' in rvSource ? seriesName(rvSource) : `${providerName(rvSource.provider)} · ${words(rvSource.basis)}`, '%', trading, 100)
  const ranks = item?.points.some(([, , rank, percentile]) => rank != null || percentile != null) ? [
    dataset('IV rank', item.points.map(([day, , rank]) => [day, rank]), name, '%', trading),
    dataset('IV percentile', item.points.map(([day, , , percentile]) => [day, percentile]), name, '%', trading)
  ] : []

  return <div className="grid gap-4">
    <section className={panel} aria-label="Volatility series coverage">
      {item ? <>
        <label className="grid max-w-xl gap-1 text-xs text-muted">Series
          <select className={field} value={seriesKey(item.summary.series)} onChange={event => setSelected(event.target.value)}>
            {data.series.map(({ summary: row }) => <option key={seriesKey(row.series)} value={seriesKey(row.series)}>
              {seriesName(row.series)} · {row.series.reference}
            </option>)}
          </select>
        </label>
        <dl className="mt-4 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5 text-xs">
          <dt className="text-muted">Provider</dt><dd>{providerName(summary.series.provider)}</dd>
          <dt className="text-muted">Method</dt><dd>{methodName(summary.series.method)} · {summary.series.reference}</dd>
          <dt className="text-muted">Requested window</dt><dd>{summary.requested_from} to {summary.expected}</dd>
          <dt className="text-muted">Actual coverage</dt><dd>{summary.first} to {summary.last} · {summary.observations}/{summary.expected_observations} sessions</dd>
          {implied && (summary.rank != null || summary.percentile != null) && <>
            <dt className="text-muted">{data.lookback} rank / percentile</dt><dd>{percent(summary.rank == null ? null : summary.rank / 100)} / {percent(summary.percentile == null ? null : summary.percentile / 100)}</dd>
          </>}
          {implied && summary.shorter_ranking && <>
            <dt className="text-muted">{rankingWindow(summary.shorter_ranking)} rank / percentile</dt>
            <dd>{percent(summary.shorter_ranking.rank == null ? null : summary.shorter_ranking.rank / 100)} / {percent(summary.shorter_ranking.percentile == null ? null : summary.shorter_ranking.percentile / 100)} · {summary.shorter_ranking.first} to {summary.shorter_ranking.last}</dd>
          </>}
          <dt className="text-muted">Latest print</dt><dd>{percent(summary.iv)} · {collectionStatus ? words(collectionStatus) : summary.last === summary.expected ? 'Current' : 'Stale'}{summary.available_at && ` · Available ${new Date(summary.available_at).toLocaleString()}`}</dd>
        </dl>
      </> : <p className="text-sm text-muted">No volatility observations are available in this lookback.</p>}
      {!item && collectionStatus && <p className="text-sm text-muted">Collection {collectionStatus}.</p>}
      {data.instrument.kind === 'index' && <p className="mt-2 text-sm text-muted">
        This history shows volatility series. Historical quotes and Greeks for individual index option contracts are unavailable here.
      </p>}
    </section>
    {(ivHistory || rvHistory) && <section className={panel} aria-label="Volatility history">
      <h2 className="mb-2 text-sm font-semibold">Volatility history</h2>
      <ResearchChart title="Volatility history" datasets={[ivHistory, rvHistory].filter((row): row is SeriesDataset => Boolean(row))} />
      <ResearchActions context={{ chart: 'volatility', series: data.instrument.symbol, kind: data.instrument.kind }} />
    </section>}
    {implied && !!ranks.length && <section className={panel}>
      <h2 className="mb-2 text-sm font-semibold">Historical rank and percentile</h2>
      <p className="text-xs text-muted">Trailing {data.lookback} ranks appear when every observation was available by that session’s cutoff.</p>
      <ResearchChart title="Historical IV rank and percentile" datasets={ranks} />
    </section>}
    <section className={panel}>
      <h2 className="mb-2 text-sm font-semibold">Underlying price</h2>
      {price && data.prices.length
        ? <><p className="text-xs text-muted">{providerName(price.provider)} · {words(price.basis)}</p>
          <ResearchChart title="Underlying price" datasets={[dataset('Price', data.prices, providerName(price.provider), price.currency ?? '', trading)]} /></>
        : <p className="text-sm text-muted">No comparable underlying price history is available.</p>}
    </section>
    <section className={panel}>
      <h2 className="mb-2 text-sm font-semibold">Volatility term structure</h2>
      {data.term_structure.some(curve => curve.length > 1) ?
        <div className="overflow-x-auto"><table className="w-full whitespace-nowrap text-left text-xs">
          <thead className="text-muted"><tr>{['Session', 'Provider / method', 'Reference', 'Tenor', 'IV'].map(value => <th scope="col" className="px-2 py-1.5" key={value}>{value}</th>)}</tr></thead>
          <tbody>{data.term_structure.filter(curve => curve.length > 1).flatMap(curve => curve.map(row =>
            <tr key={seriesKey(row.series)} className="border-t border-edge">
              <td className="px-2 py-1.5">{row.session_date}</td>
              <td className="px-2 py-1.5">{providerName(row.series.provider)} · {methodName(row.series.method)}</td>
              <td className="px-2 py-1.5 text-muted">{row.series.reference}</td>
              <td className="px-2 py-1.5">{row.series.tenor_days}D</td>
              <td className="px-2 py-1.5 font-mono">{percent(row.close)}</td>
            </tr>
          ))}</tbody>
        </table></div> : <p className="text-sm text-muted">No matched multi-tenor capture is available.</p>}
    </section>
  </div>
}

export default function VolatilityInstrument() {
  const { instrument = '' } = useParams()
  const [params, setParams] = useSearchParams()
  const lookback = params.get('lookback') ?? '1Y'
  const { data, loading, error } = useApi(signal => optionsResearch.instrument(instrument, lookback, signal), [instrument, lookback])
  return <>
    <PageHeader eyebrow="Options · Volatility" title={data?.instrument.symbol ?? 'Instrument volatility'}
      subtitle={data?.instrument.name ?? ''}
      actions={<div className="flex items-center gap-3">
        <label className="grid gap-1 text-xs text-muted">Lookback
          <select className={field} value={lookback} onChange={event => {
            const next = new URLSearchParams(params)
            next.set('lookback', event.target.value)
            setParams(next)
          }}>
            {(data?.lookbacks ?? [lookback]).map(value => <option key={value}>{value}</option>)}
          </select>
        </label>
        <Link to={{ pathname: '/options/volatility', search: params.toString() }} className={`text-sm ${link}`}>Back to volatility</Link></div>} />
    {loading && <LoadingState compact label="Loading instrument history…" />}
    {error && <p role="alert" className="text-sm text-negative">{error}</p>}
    {!loading && !error && data && <InstrumentHistory key={instrument + lookback} data={data} />}
  </>
}
