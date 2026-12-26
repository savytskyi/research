import { CryptoError } from './CryptoError'
import { formatDistanceStrict } from 'date-fns'
import { useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { amount, CollectionSettings, pct } from './MarketOverview'
import { useCryptoPoll } from './useCryptoPoll'
import { PRICE_DIRECTION } from '@savytskyi/charts/core/theme'
import { ChartFrame } from '@savytskyi/charts/components/ChartFrame'
import { ComparisonChart } from '@savytskyi/charts/views/ComparisonChart'
import { OhlcvChart } from '@savytskyi/charts/views/OhlcvChart'
import { ResearchActions } from '../../components/ResearchActions'
import { chartTimeframe, technicalActions } from '../../lib/researchActions.ts'
import type { ComparisonSeries } from '@savytskyi/charts/engine/controller/line-chart'
import { DataFreshness } from '../../components/DataFreshness'
import { ErrorState, LoadingState, RefreshStatus } from '../../components/LoadingState'
import { PageHeader } from '../../components/PageHeader'
import { useApi } from '../../hooks/useApi'
import {
  EXCHANGES, RANGES, SOURCES, asOhlcv, closeSpread, loadMarkets, title,
  ageLabel, instrumentLink, instrumentQuery, shownTicker, withLiveBars,
  type Asset, type Catalog, type Exchange, type Listing, type LiveTick, type Market, type MarketData, type Point, type Range,
} from './marketData'
import { utcMinute } from '../../../shared/lib/format.ts'

type View = 'overview' | 'prices'
type InputSeries = { market: Market; points: Point[]; label?: string }

const TITLES: Record<View, string> = {
  overview: 'Instrument overview',
  prices: 'Price comparison',
}
const COLOR: Record<Exchange, string> = { binance: '#f5b942', kraken: '#ad9afe', hyperliquid: '#59d5bc' }
const SELECT = 'rounded-md border border-edge bg-panel px-2 py-1 text-sm text-foreground'
const number = new Intl.NumberFormat(undefined, { maximumSignificantDigits: 8 })
const value = (amount: number | null | undefined) => amount == null ? '—' : number.format(amount)
const candleStatus = (market: Market, interval: number) => {
  const hasGaps = market.bars.some(([time, , , , , , , count], index) => {
    const next = market.bars[index + 1]
    return (next != null && next[0] - time > interval)
      || (index > 0 && next != null && count < interval / 60_000)
  })
  const last = market.bars.at(-1)
  if (!last) return ''
  return ` Latest candle minute ${utcMinute(last[6])}.${hasGaps ? ' History includes missing minutes.' : ''}`
}

function Lines({ name, notes, series, unit, kind, priceDirection }: {
  name: string; notes?: string; series: InputSeries[]; unit: string; kind?: 'bar'; priceDirection?: boolean
}) {
  const spec = useMemo(() => {
    const lines: ComparisonSeries[] = series.filter(item => item.points.length).map(({ market, points, label }) => ({
      id: market.id, label: label ?? title(market), unit, kind,
      color: COLOR[market.exchange], dash: market.market === 'spot' && !kind ? [4, 3] : undefined,
      formatValue: amount => `${value(amount)} ${unit === 'native quote' ? market.quote : unit}`,
      data: {
        time: BigInt64Array.from(points.map(point => BigInt(point[0]))),
        value: Float64Array.from(points.map(point => point[1])),
        present: new Uint8Array(points.length).fill(1),
      },
    }))
    return { axis: 'time' as const, series: lines, formatTime: utcMinute }
  }, [series, unit, kind])

  const style = useMemo(() => priceDirection ? { priceDirection: PRICE_DIRECTION } : undefined, [priceDirection])
  return <ChartFrame status="ready" title={name} subtitle={notes} empty={!spec.series.length} emptyLabel="No observations in this range.">
    <ComparisonChart spec={spec} style={style} height={300} ariaLabel={name} brush />
  </ChartFrame>
}

function ListingTable({ markets }: { markets: Market[] }) {
  return <div className="overflow-x-auto rounded-xl border border-edge bg-panel">
    <table className="w-full whitespace-nowrap text-left text-sm">
      <thead className="text-muted"><tr>
        {['Exchange', 'Market', 'Symbol', 'Latest close', 'Close time', 'Mark', 'Index / oracle', 'Mark premium (bp)', 'Snapshot time'].map(label =>
          <th key={label} scope="col" className="px-3 py-2">{label}</th>)}
      </tr></thead>
      <tbody>{markets.map(market => {
        const bar = market.bars.at(-1)
        const mark = market.context?.[1]
        const index = market.context?.[2]
        const premium = mark != null && index != null && index > 0 ? 10_000 * (mark / index - 1) : null
        return <tr key={market.id} className="border-t border-edge">
          <td className="px-3 py-2">{EXCHANGES[market.exchange]}</td>
          <td className="px-3 py-2">{market.market === 'spot' ? 'Spot' : 'Perpetual'}</td>
          <td className="px-3 py-2 font-mono"><Link className="text-accent-text hover:underline" to={instrumentLink(market.id)}>{market.symbol}</Link></td>
          <td className="px-3 py-2 font-mono">{bar ? `${value(bar[4])} ${market.quote}` : '—'}</td>
          <td className="px-3 py-2 text-muted">{bar ? utcMinute(bar[6] + 60_000) : '—'}</td>
          <td className="px-3 py-2 font-mono">{value(mark)}</td>
          <td className="px-3 py-2 font-mono">{value(index)}</td>
          <td className="px-3 py-2 font-mono">{value(premium)}</td>
          <td className="px-3 py-2 text-muted">{market.context ? utcMinute(market.context[0]) : '—'}</td>
        </tr>
      })}</tbody>
    </table>
  </div>
}

function PriceResearch({ id, intervalMs }: { id: string; intervalMs: number }) {
  const timeframe = chartTimeframe(intervalMs)
  return <ResearchActions context={{ chart: 'crypto', instrument: id, timeframe }} actions={technicalActions(id, timeframe)} />
}

function Overview({ markets, intervalMs }: { markets: Market[]; intervalMs: number }) {
  const [listing, setListing] = useState('')
  const rawMarket = markets.find(item => item.id === listing) ?? markets.find(item => item.bars.length) ?? markets[0]
  const { data: live } = useCryptoPoll<LiveTick>(`live?${instrumentQuery(rawMarket?.id ?? '')}`, 2000)
  const market = rawMarket ? withLiveBars(rawMarket, intervalMs, live?.bars?.filter(bar => Date.now() - bar[0] <= 180_000) ?? []) : undefined
  if (!market) return null
  return <>
    <ListingTable markets={markets} />
    <ChartFrame
      status="ready"
      title="Price and volume"
      subtitle={`Volume in ${market.volumeUnit}.${candleStatus(market, intervalMs)}`}
      empty={!market.bars.length} emptyLabel="No completed candles for this listing in the selected range."
      toolbar={<label className="flex items-center gap-2 text-sm text-muted">Listing
        <select className={SELECT} value={market.id} onChange={event => setListing(event.target.value)}>
          {markets.map(item => <option value={item.id} key={item.id}>{title(item)}</option>)}
        </select>
      </label>}
    >
      <OhlcvChart data={asOhlcv(market, intervalMs)} legend={market.symbol} brush />
    </ChartFrame>
    <PriceResearch id={market.id} intervalMs={intervalMs} />
  </>
}

function Prices({ markets }: { markets: Market[] }) {
  const [type, setType] = useState<Market['market']>('perp')
  const [reference, setReference] = useState('')
  const selected = markets.filter(market => market.market === type)
  const anchor = selected.find(market => market.id === reference && market.bars.length)
    ?? selected.find(market => market.bars.length) ?? selected[0]
  const prices: InputSeries[] = selected.map(market => ({
    market, points: market.bars.map(bar => [bar[6], bar[4]]),
  }))
  const basis = markets.flatMap(market => {
    if (market.market !== 'perp') return []
    const spot = markets.find(other => other.market === 'spot' && other.exchange === market.exchange && other.quote === market.quote)
    return spot ? [{ market, points: closeSpread(market.bars, spot.bars), label: EXCHANGES[market.exchange] }] : []
  })
  const spreads = anchor ? selected.filter(market => market.id !== anchor.id).map(market => ({
    market, points: closeSpread(market.bars, anchor.bars), label: `${title(market)} / ${title(anchor)}`,
  })) : []
  const volumes = [...new Set(selected.map(market => market.volumeUnit))]
  return <>
    <div className="flex flex-wrap gap-3">
      <label className="flex items-center gap-2 text-sm text-muted">Market
        <select className={SELECT} value={type} onChange={event => setType(event.target.value as Market['market'])}>
          <option value="perp">Perpetual</option><option value="spot">Spot</option>
        </select>
      </label>
      {anchor && selected.length > 1 ? <label className="flex items-center gap-2 text-sm text-muted">Spread reference
        <select className={SELECT} value={anchor.id} onChange={event => setReference(event.target.value)}>
          {selected.map(market => <option value={market.id} key={market.id} disabled={!market.bars.length}>{title(market)} · {market.symbol}</option>)}
        </select>
      </label> : null}
    </div>
    <Lines priceDirection name="Traded closes" notes="Prices are in each listing’s native quote currency." series={prices} unit="native quote" />
    <Lines
      name="Spot–perpetual basis"
      notes="Perpetual close divided by same-venue, same-quote spot close, minus one. Both closes come from the same minute."
      series={basis}
      unit="bp"
    />
    <Lines
      name="Cross-exchange spreads"
      notes="The ratio uses same-minute native quotes and includes any USD, USDT or USDC price difference."
      series={spreads}
      unit="bp"
    />
    {volumes.map(unit => <Lines key={unit} name={`Traded volume · ${unit}`} kind="bar" unit={unit}
      series={selected.filter(market => market.volumeUnit === unit).map(market => ({
        market, points: market.bars.map(bar => [bar[0], bar[5]]),
      }))} />)}
  </>
}

function Positioning({ markets }: { markets: Market[] }) {
  const perps = markets.filter(market => market.market === 'perp')
  const units = [...new Set(perps.map(market => market.oiUnit))]
  return <>
    <Lines name="Settled funding" notes="Each print is the percentage paid at that venue’s settlement. Settlement intervals vary." unit="%"
      kind="bar" series={perps.map(market => ({ market, points: market.funding.map(([t, rate]) => [t, rate * 100]) }))} />
    {units.map(unit => <Lines key={unit} name={`Open interest · ${unit}`} unit={unit}
      notes="Hyperliquid history begins with the first collected snapshot."
      series={perps.filter(market => market.oiUnit === unit).map(market => ({ market, points: market.openInterest }))} />)}
  </>
}

export default function CryptoPage({ view, asset }: { view: View; asset: Asset }) {
  const [range, setRange] = useState<Range>('1d')
  const [refresh, setRefresh] = useState(0)
  const { data, loading, error, refreshing } = useApi(signal => loadMarkets(asset, range, view, signal), [asset, range, view], { refreshKey: refresh, retainOnError: true })
  return <div className="space-y-4">
    <Link to="/crypto" className="text-sm text-accent-text hover:underline">‹ Market overview and search</Link>
    <PageHeader title={TITLES[view]} eyebrow={`Crypto · ${asset}`} subtitle="Binance, Kraken and Hyperliquid"
      actions={<div className="flex flex-wrap gap-2">
        <Link
          className={SELECT}
          to={`/crypto/${asset.toLowerCase()}/${view === 'prices' ? 'overview' : 'prices'}`}
        >
          {view === 'prices' ? 'Instrument overview' : 'Price comparison'}
        </Link>
        <Link className={SELECT} to={`/crypto/${asset.toLowerCase()}/positioning`}>Funding and open interest</Link>
        <Link className={SELECT} to={`/crypto/${asset.toLowerCase()}/flow`}>Order flow</Link>
        {(asset === 'BTC' || asset === 'ETH') && <Link className={SELECT} to={`/crypto/options?asset=${asset}`}>Options</Link>}
        <Link className={SELECT} to={`/crypto/research/assets?entity=${asset.toLowerCase()}`}>Fundamentals</Link>
      </div>} />
    <div className="flex flex-wrap items-center gap-3">
      <label className="flex items-center gap-2 text-sm text-muted">Range
        <select className={SELECT} value={range} onChange={event => setRange(event.target.value as Range)}>
          {Object.entries(RANGES).map(([id, label]) => <option value={id} key={id}>{label}</option>)}
        </select>
      </label>
      <button type="button" className={SELECT} disabled={loading || refreshing} onClick={() => setRefresh(previous => previous + 1)}>Refresh</button>
    </div>
    <DataFreshness sources={SOURCES} />
    {data && <RefreshStatus refreshing={refreshing} error={error} context={`${asset} · ${RANGES[range]}`} retry={() => setRefresh(n => n + 1)} />}
    {!!data?.unavailable?.length && <p role="status" className="text-sm text-muted">
      History temporarily unavailable for {data.unavailable.map(exchange => EXCHANGES[exchange]).join(', ')}.
    </p>}
    {loading ? <LoadingState label="Loading crypto markets…" /> : !data
      ? <ErrorState message={error ?? 'Crypto market data is unavailable'} context={`${asset} · Binance, Kraken and Hyperliquid`} retry={() => setRefresh(n => n + 1)} />
      : view === 'overview' ? <Overview key={asset} markets={data.markets} intervalMs={data.intervalMs} />
      : <Prices key={asset} markets={data.markets} />}
  </div>
}

const specificationLabels: Record<string, string> = {
  tickSize: 'Price tick', quantityStep: 'Quantity step', quantityDecimals: 'Quantity decimals',
  minimumQuantity: 'Minimum quantity', contractSize: 'Contract size', collateral: 'Collateral',
  contractType: 'Contract type', maxLeverage: 'Maximum leverage', dex: 'Hyperliquid DEX',
  nativeBase: 'Native base ID', nativeQuote: 'Native quote ID', index: 'Market index',
  baseTokenId: 'Base token ID', quoteTokenId: 'Quote token ID',
}

export function InstrumentPage() {
  const [search] = useSearchParams()
  const id = search.get('instrument') ?? ''
  const { data: catalog, error } = useCryptoPoll<Catalog>(`catalog?${instrumentQuery(id)}`, 15_000)
  const listing = catalog?.listings.find(item => item.id === id)
  return <>
    <Link to="/crypto" className="mb-3 inline-block text-sm text-accent-text hover:underline">‹ Market overview and search</Link>
    {listing ? <InstrumentDetail key={id} listing={listing} selection={catalog?.selection} />
      : error || !id ? <CryptoError message={error ?? 'Choose an instrument from the Crypto overview.'} />
      : catalog?.ready ? <CryptoError message="Instrument not found in the exchange catalog." />
      : <LoadingState label="Loading instrument…" />}
  </>
}

function InstrumentDetail({ listing, selection }: { listing: Listing; selection?: Catalog['selection'] }) {
  const [range, setRange] = useState<Range>('1d')
  const query = instrumentQuery(listing.id)
  const { data: history, error } = useCryptoPoll<MarketData>(`markets?${query}&range=${range}`, 30_000)
  const { data: live } = useCryptoPoll<LiveTick>(`live?${query}`, 2000)
  const now = Date.now()
  const ticker = shownTicker(listing, now, live)
  // The chart's timestamps are bucket starts. The stored sample has its own observation time.
  const historicalInterestAge = ticker.openInterest == null && live?.restInterest != null
    && live.interestAt != null && live.interestAt > 0 && live.interestAt <= now
    ? formatDistanceStrict(live.interestAt, now, { addSuffix: true }) : null
  const rawMarket = history?.markets[0]
  const minutes = live?.bars?.filter(bar => now - bar[0] <= 180_000) ?? []
  const interval = history?.intervalMs ?? 60_000
  const market = rawMarket ? withLiveBars(rawMarket, interval, minutes)
    : minutes.length ? { ...listing, bars: minutes, context: null, funding: [], openInterest: [] } : undefined
  const lastClose = rawMarket?.bars.at(-1)
  const quoteAge = ageLabel(now, (live?.bid != null || live?.ask != null) ? live.quoteAt : undefined)
  const price = ticker.price ?? lastClose?.[4]
  const priceType = ticker.markPrice ? 'Mark price' : 'Last price'
  const priceAge = ticker.price == null && lastClose ? ageLabel(now, undefined, lastClose[6] + 60_000) : ticker.age
  const specs = Object.entries(listing.specs).filter(([, entry]) => entry !== null && entry !== '')
  return <div className="space-y-4">
    <PageHeader eyebrow={`Crypto · ${EXCHANGES[listing.exchange]}`} title={`${listing.base}/${listing.quote}`}
      subtitle={`${listing.symbol} · ${listing.market === 'spot' ? 'Spot' : 'Perpetual'} · ${listing.status.replaceAll('_', ' ')}`}
      actions={<div className="flex flex-wrap items-center gap-3">
        <Link className={SELECT} to={`/crypto/flow?${query}`}>Order flow</Link>
        <Link className={SELECT} to={`/crypto/research/assets?entity=${encodeURIComponent(listing.base.toLowerCase())}`}>Fundamentals</Link>
        {(listing.base === 'BTC' || listing.base === 'ETH') && <Link className={SELECT} to={`/crypto/options?asset=${listing.base}`}>Options</Link>}
        {listing.market === 'perp' && <Link className={SELECT} to={`/crypto/derivatives?${query}`}>Derivatives research</Link>}
        <CollectionSettings item={listing} saved={selection} />
      </div>} />
    <dl className="grid gap-3 rounded-xl border border-edge bg-panel p-4 sm:grid-cols-3 lg:grid-cols-6">
      <div><dt className="text-xs text-muted">{priceType} · {priceAge}</dt><dd className="font-mono">{amount(price)}</dd></div>
      <div><dt className="text-xs text-muted">Bid / ask · {quoteAge}</dt><dd className="font-mono">{amount(live?.bid)} / {amount(live?.ask)}</dd></div>
      <div><dt className="text-xs text-muted">24h return</dt><dd className="font-mono">{pct(ticker.return24h)}</dd></div>
      <div><dt className="text-xs text-muted">24h volume · {listing.volumeUnit}</dt><dd className="font-mono">{amount(ticker.volume24h)}</dd></div>
      {listing.market === 'perp' && <>
        <div><dt className="text-xs text-muted">Funding</dt><dd className="font-mono">{ticker.funding == null ? '—' : pct(100 * ticker.funding)}</dd></div>
        <div><dt className="text-xs text-muted">Open interest · {listing.oiUnit}</dt>
          <dd className="font-mono">{ticker.openInterest == null ? 'Unavailable' : amount(ticker.openInterest)}</dd></div>
        {historicalInterestAge && <div><dt className="text-xs text-muted">Historical open interest · {listing.oiUnit}</dt>
          <dd className="font-mono">{amount(live?.restInterest)} <span className="text-xs text-muted">· {historicalInterestAge}</span></dd></div>}
      </>}
    </dl>
    {market ? <ChartFrame
      status="ready"
      title="Price and volume"
      subtitle={`Volume in ${listing.volumeUnit}.${candleStatus(
        market,
        interval
      )}${!history && !error ? ' Showing available live candles while history loads.' : ''}`}
      empty={!market.bars.length}
      emptyLabel="No candles collected for this instrument in this range."
      toolbar={<label className="flex items-center gap-2 text-sm text-muted">Range
        <select className={SELECT} value={range} onChange={event => setRange(event.target.value as Range)}>
          {Object.entries(RANGES).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
        </select>
      </label>}
    >
      <OhlcvChart data={asOhlcv(market, interval)} legend={listing.symbol} brush />
    </ChartFrame> : error ? <CryptoError message={error} /> : <LoadingState label="Loading candle history…" />}
    {market && error && <CryptoError message={error} />}
    {market && <PriceResearch id={listing.id} intervalMs={interval} />}
    {rawMarket && listing.market === 'perp' && <Positioning markets={[rawMarket]} />}
    {!!specs.length && <details className="rounded-xl border border-edge bg-panel p-4 text-sm">
      <summary className="cursor-pointer">Instrument specifications</summary>
      <dl className="mt-3 grid gap-2 sm:grid-cols-3">
        {specs.map(([name, entry]) => <div key={name}>
          <dt className="text-xs text-muted">{specificationLabels[name] ?? name}</dt><dd className="break-all font-mono">{entry}</dd>
        </div>)}
      </dl>
    </details>}
  </div>
}
