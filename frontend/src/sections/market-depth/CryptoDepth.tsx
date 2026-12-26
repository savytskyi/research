import { useRef } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { PageHeader } from '../../components/PageHeader'
import { ErrorState, LoadingState } from '../../components/LoadingState'
import { EXCHANGES, instrumentQuery, type Catalog } from '../../lib/cryptoMarketData'
import { useCryptoPoll } from '../../hooks/useCryptoPoll'
import { useApi } from '../../hooks/useApi'
import { get, RangeControls, RangeCoverage, type Coverage } from './HistorySelection'
import { useDepthPreferences } from './useDepthPreferences'
import type { SavedRange } from './depthSelection'
import HistoricalHeatmap from './HistoricalHeatmap'
import AggregateCryptoDepth from './AggregateCryptoDepth'
const incremental = new Set(['binance:spot:BTCUSDT', 'binance:spot:ETHUSDT', 'kraken:spot:XXBTZUSD', 'kraken:spot:XETHZUSD'])
const control = 'rounded-md border border-edge bg-panel px-3 py-2 text-sm'
const venue = (exchange: string) => EXCHANGES[exchange as keyof typeof EXCHANGES] ?? exchange.toUpperCase()

type CryptoRange = Coverage & { from_date: string; through: string; start_ms: number; end_ms: number; historical: boolean }

function ArchiveView({ id, against, end, window }: { id: string; against?: string; end: string; window?: string }) {
  const { value, save } = useDepthPreferences()
  const scope = `crypto:${id}`
  const saved = value.ranges?.[scope]
  const explicit = Boolean(end || window)
  const archive = useApi(signal => explicit ? Promise.resolve(null) : get<CryptoRange>('crypto-selection', {
    instrument: id, ...(saved && typeof saved === 'object' ? saved : {}),
  }, signal), [id, explicit, saved])
  function setRange(range?: SavedRange) {
    const ranges = { ...value.ranges }
    if (range) ranges[scope] = range
    else delete ranges[scope]
    save({ ...value, ranges })
  }

  if (explicit) return <HistoricalHeatmap source="crypto" contract={id} cryptoWindow={window ?? '1h'}
    cryptoEnd={end} incremental={incremental.has(id)} against={against} research={against ? undefined : id} />
  if (archive.loading) return <LoadingState compact label="Loading archive coverage" />
  if (!archive.data) return <ErrorState message={archive.error ?? 'Archive coverage is unavailable'} />
  const data = archive.data
  const range = { from: data.from_date, through: data.through }
  return <>
    <RangeControls key={`${range.from}:${range.through}`} range={range} setRange={setRange} limit={31} allowAll={false} utc />
    <RangeCoverage data={data} range={range} historical={data.historical} />
    {data.end_ms > data.start_ms && <HistoricalHeatmap source="crypto" contract={id}
      cryptoRange={[data.start_ms, data.end_ms]} incremental={incremental.has(id)} against={against} research={against ? undefined : id} />}
  </>
}

export default function CryptoDepth({ embedded = false }: { embedded?: boolean }) {
  const [params, setParams] = useSearchParams()
  const scope: Record<string, string> = embedded ? { source: 'crypto' } : {}
  const aggregate = params.get('view') === 'aggregate'
  const { value, save, error: settingsError } = useDepthPreferences()
  const id = params.get('instrument') ?? value.crypto ?? 'binance:spot:BTCUSDT'
  const requestedWindow = params.get('window')
  const window = requestedWindow && ['1h', '6h', '24h'].includes(requestedWindow) ? requestedWindow : undefined
  const requestedEnd = params.get('end') ?? ''
  const end = Number.isFinite(Date.parse(requestedEnd)) ? requestedEnd : ''
  // Only the initial deep link may need an extra listing outside the flow scope.
  const initialListing = useRef(id)
  const query = new URLSearchParams({ scope: 'flow', instrument: initialListing.current })
  const { data: catalog, error } = useCryptoPoll<Catalog>(`catalog?${query}`, 30_000, 35_000, { retainOnError: true, enabled: !aggregate })
  const item = catalog?.listings.find(entry => entry.id === id)
  const compatible = item?.market === 'spot' && item.volumeUnit === item.base
    ? catalog?.listings.filter(entry => entry.exchange !== item.exchange && entry.market === 'spot' &&
      entry.base === item.base && entry.quote === item.quote && entry.volumeUnit === entry.base) ?? []
    : []
  const against = params.get('against') ?? undefined
  return <div className="space-y-4">
    <PageHeader eyebrow="Crypto" title={embedded ? "Heatmap" : "Market Depth"}
      actions={<div className="flex flex-wrap gap-2">
        <button type="button" className={control} onClick={() => {
          const next = new URLSearchParams(params)
          if (aggregate) next.delete('view')
          else next.set('view', 'aggregate')
          setParams(next)
        }}>{aggregate ? 'Venue and listing view' : 'Cross-exchange aggregate'}</button>
        <Link className={control} to={`/crypto/flow?${instrumentQuery(id)}`}>Order flow</Link>
      </div>} />
    {aggregate ? <AggregateCryptoDepth /> : !catalog ? error ? <ErrorState hint={null} message={error} /> : <LoadingState compact label="Loading crypto listings" /> :
      <>
        <label className="text-sm">Venue and listing <select className={control} value={id}
          onChange={event => {
            save({ ...value, crypto: event.target.value })
            setParams({ ...scope, ...(window ? { window } : {}), ...(end ? { end } : {}) })
          }}>
          {!item && <option value={id}>Choose a listing</option>}
          {catalog.listings.map(entry => <option key={entry.id} value={entry.id}>
            {venue(entry.exchange)} · {entry.symbol} · {entry.market}
          </option>)}
        </select></label>
        {!!compatible.length && <label className="ml-3 text-sm">Combine with <select className={control} value={against ?? ''}
          onChange={event => setParams({ ...scope, instrument: id, ...(window ? { window } : {}), ...(end ? { end } : {}),
            ...(event.target.value ? { against: event.target.value } : {}) })}>
          <option value="">Single venue</option>
          {against && !compatible.some(entry => entry.id === against) && <option value={against}>{against}</option>}
          {compatible.map(entry => <option key={entry.id} value={entry.id}>{venue(entry.exchange)} · {entry.symbol}</option>)}
        </select></label>}
        {settingsError && <p role="status" className="text-xs text-muted">{settingsError}</p>}
        {error && <p role="status" className="text-xs text-muted">Listing refresh failed. {error}</p>}
        <ArchiveView key={`${id}:${window}:${end}:${params.get('against') ?? ''}`} id={id} window={window} end={end} against={against} />
      </>}
  </div>
}
