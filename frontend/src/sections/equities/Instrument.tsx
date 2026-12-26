import { lazy, Suspense, useEffect, useMemo, useState } from 'react'
import { Link, useParams, useSearchParams } from 'react-router-dom'
import { OhlcvChart } from '@savytskyi/charts/views/OhlcvChart'
import { ResearchActions } from '../../components/ResearchActions'
import { technicalActions } from '../../lib/researchActions.ts'
import { ErrorState, LoadingState, RefreshStatus } from '../../components/LoadingState.tsx'
import { PageHeader } from '../../components/PageHeader.tsx'
import { ContentPanel } from '../../components/ContentPanel.tsx'
import { useApi } from '../../hooks/useApi.ts'
import { bases, kinds, loadOverview, providers, refreshOverview, seriesLabel, toChart, type Overview } from './data.ts'

import { ResearchChart } from '../../components/ResearchChart.tsx'
import { IndexBreadth, majorBreadthIndices } from './IndexBreadth.tsx'
import { InstrumentCollection } from './Collection.tsx'
import { InstrumentVolatility } from './Volatility.tsx'

const InstrumentOptions = lazy(() => import('./Options.tsx').then(module => ({ default: module.InstrumentOptions })))

const control = 'rounded-md border border-edge bg-panel px-2 py-1.5 text-sm text-white'
const format = new Intl.NumberFormat(undefined, { maximumFractionDigits: 4, minimumFractionDigits: 2 })

export default function Instrument() {
  const { id = '' } = useParams()
  const [query, setQuery] = useSearchParams()
  const interval = query.get('interval') === '1m' ? '1m' : '1d'
  const series = query.get('series') ?? ''
  const days = query.get('days') ?? (interval === '1m' ? '7' : '90')
  const overviewQuery = new URLSearchParams(query)
  overviewQuery.delete('tab')
  const optionsQuery = new URLSearchParams(overviewQuery)
  optionsQuery.set('tab', 'options')
  const [revision, setRevision] = useState(0)
  const { data: local, error, loading, refreshing } = useApi(signal => loadOverview(id, interval, series, days, signal), [id, interval, series, days], { refreshKey: revision, retainOnError: true })
  const [refreshed, setRefreshed] = useState<{ local: Overview; data: Overview }>()
  const data = refreshed?.local === local ? refreshed?.data : local

  useEffect(() => {
    if (query.get('tab') === 'options' || local?.price_status !== 'needs refresh' || loading || error) return
    const controller = new AbortController()
    void refreshOverview(id, interval, series, days, controller.signal).then(data => {
      if (!controller.signal.aborted) setRefreshed({ local, data })
    }).catch(() => {
      if (!controller.signal.aborted) setRefreshed({ local, data: { ...local, price_status: 'unavailable' } })
    })
    return () => controller.abort()
  }, [local, loading, id, interval, series, days, query, error])
  const chart = useMemo(() => data?.selected && data.bars.length ? toChart(data.instrument, data.selected, data.bars) : null, [data])

  if (loading) return <LoadingState label="Loading equity history…" />
  if (!data) return <div className="space-y-3">
    <ErrorState message={error || 'Instrument unavailable'} context="Equity instrument history" retry={() => setRevision(n => n + 1)} />
    <Link className="text-sm text-accent-text" to="/equities/instruments">Back to instruments</Link>
  </div>

  const { instrument, selected, bars } = data
  const last = bars.at(-1)
  const choices = data.series.filter(candidate => candidate.interval === interval)
  return <>
    <PageHeader
      eyebrow="Equities"
      title={`${instrument.symbol} · ${instrument.name}`}
      subtitle={`${kinds[instrument.kind]} · ${instrument.venue} · ${instrument.kind === 'index' ? 'Index points' : instrument.currency} · ${instrument.timezone}`}
      actions={<>
        {instrument.kind === 'etf' && <Link className="text-sm text-accent-text hover:underline"
          to={`/equities/etfs/${encodeURIComponent(instrument.symbol)}`}>ETF research</Link>}
        {instrument.research && <Link className="text-sm text-accent-text hover:underline" to={`/equities/companies/${id}`}>Company research</Link>}
        <Link className="text-sm text-accent-text hover:underline" to="/equities/instruments">Back to instruments</Link>
      </>}
    />
    <RefreshStatus refreshing={refreshing} error={error} context="Equity instrument history" retry={() => setRevision(n => n + 1)} />
    {instrument.kind !== 'index' && instrument.references.ibkr && <nav aria-label="Instrument views" className="mb-4 flex gap-4 border-b border-edge text-sm">
      <Link to={{ search: overviewQuery.toString() }} aria-current={query.get('tab') !== 'options' ? 'page' : undefined}
        className="pb-2 text-accent-text aria-[current=page]:border-b aria-[current=page]:border-accent">Overview</Link>
      <Link to={{ search: optionsQuery.toString() }} aria-current={query.get('tab') === 'options' ? 'page' : undefined}
        className="pb-2 text-accent-text aria-[current=page]:border-b aria-[current=page]:border-accent">Options</Link>
    </nav>}
    {query.get('tab') === 'options' && instrument.kind !== 'index' && instrument.references.ibkr
      ? <Suspense fallback={<LoadingState label="Loading options…" />}><InstrumentOptions key={id} id={id} /></Suspense> : <div className="space-y-4">
      <ContentPanel title="Historical prices" sources={[]} actions={<>
        <label className="flex items-center gap-2 text-xs text-muted">Interval
          <select
              className={control}
              aria-label="Interval"
              value={interval}
              onChange={event => setQuery({
                interval: event.target.value,
                days: event.target.value === '1m' ? '7' : '90'
              })}
            >
            <option value="1d">Daily</option><option value="1m">1 minute</option>
          </select>
        </label>
        <label className="flex items-center gap-2 text-xs text-muted">History
          <select className={control} value={days} onChange={event => setQuery({ interval, series, days: event.target.value })}>
            {interval === '1d' ? <><option value="30">1 month</option><option value="90">3 months</option>
              <option value="365">1 year</option></> : <option value="7">Latest session</option>}
            <option value="all">Local archive</option>
          </select>
        </label>
        {choices.length > 0 && <label className="flex items-center gap-2 text-xs text-muted">Series
          <select className={`${control} max-w-full`} aria-label="Series" value={series}
            onChange={event => setQuery({ interval, days, series: event.target.value })}>
            <option value="">Automatic</option>
            {choices.map(candidate => <option key={candidate.key} value={candidate.key}>{seriesLabel(candidate)}</option>)}
          </select>
        </label>}
      </>}>
        {data.price_status && !['updated', 'current'].includes(data.price_status) && <p className="text-xs text-muted" role="status">
          {data.price_status === 'needs refresh' ? 'Checking for missing or stale bars…' :
            data.price_status === 'deferred' ? 'History refresh deferred while the broker is busy.' :
              data.price_status === 'recently checked' ? 'This date range was checked recently.' : 'The requested bars are unavailable from current providers.'}
        </p>}
        {data.benchmark_closes?.length ? <ResearchChart priceDirection title="Distribution-adjusted closes" datasets={[{
          kind: 'series', meta: { id: 'xop-adjusted-close', title: 'Adjusted close', source: 'Interactive Brokers',
            unit: instrument.currency, frequency: 'daily', timeBasis: 'period' },
          time: data.benchmark_closes.map(([day]) => Date.parse(day)),
          value: data.benchmark_closes.map(([, close]) => close),
        }]} /> : last && selected && chart ? <>
          <div className="flex flex-wrap items-baseline gap-x-4 gap-y-1">
            <span className="font-mono text-xl font-semibold text-white">{format.format(last.close)}</span>
            <span className="text-xs text-muted">
              {bases[selected.basis]} close · {interval === '1d' ? last.date : new Date(last.time).toLocaleString(undefined,
                { timeZone: instrument.timezone, dateStyle: 'medium', timeStyle: 'short' })}
            </span>
            {last.adjusted_close !== null && <span className="text-xs text-muted">
              Split- and dividend-adjusted close {format.format(last.adjusted_close)}
            </span>}
          </div>
          <OhlcvChart key={chart.meta.id} data={chart} legend={instrument.symbol}
            range={bars.length > 1 && bars.length < 60 ? [bars[0].time, last.time] : undefined} brush />
          <p className="text-xs text-muted">
            {seriesLabel(selected)} · {bars.length.toLocaleString()} bars · {bars[0].date} to {last.date} · {bars.some(row => row.origin === 'stream') ? 'Includes streamed minutes pending historical reconciliation' : 'Historical feed, latency unverified'}
          </p>
          {interval === '1d' ? <ResearchActions context={{ chart: 'equity', instrument: `equity:${id}`, timeframe: '1d' }} actions={technicalActions(`equity:${id}`, '1d')} /> : null}
        </> : <p className="py-4 text-sm text-muted">
          {choices.length ? 'Choose a price series to view this interval.' :
            data.series.length ? 'No bars have been collected for this interval.' : 'No historical bars have been collected for this instrument.'}
        </p>}
      </ContentPanel>
      {instrument.kind === 'index' && majorBreadthIndices.some(symbol => symbol === instrument.symbol) &&
        <IndexBreadth key={`breadth-${id}`} fixed={instrument.symbol} />}
      {instrument.kind !== 'index' && instrument.references.ibkr && <InstrumentVolatility key={`volatility-${id}`} id={id} />}
      <InstrumentCollection key={`collection-${id}`} data={data} reload={() => setRevision(value => value + 1)} />
      <ContentPanel title="Provider identifiers" sources={[]}>
        <dl className="grid gap-3 sm:grid-cols-3">
          {Object.entries(instrument.references).map(([provider, ref]) => <div key={provider}>
            <dt className="text-xs text-muted">{providers[provider as keyof typeof providers]}</dt>
            <dd className="mt-1 font-mono text-sm text-white">{ref.value}{ref.exchange ? ` · ${ref.exchange}` : ''}</dd>
          </div>)}
        </dl>
      </ContentPanel>
    </div>}
  </>
}
