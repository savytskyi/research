import { CryptoError } from './CryptoError'
import { useMemo, useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { ResearchChart as Chart, type Line } from './ResearchChart'
import { PageHeader } from '../../components/PageHeader'
import { LoadingState } from '../../components/LoadingState'
import { EXCHANGES, RANGES, instrumentLink, type Exchange, type Point, type Range } from './marketData'
import { useCryptoPoll } from './useCryptoPoll'
import { utcMinute } from '../../../shared/lib/format'
import { compactFormat } from '../../lib/numbers'

const views = {
  interest: 'Open interest', funding: 'Funding', liquidations: 'Liquidations', positioning: 'Positioning',
} as const
type View = keyof typeof views
type Series = Record<string, Point[]>
type Market = { id: string; exchange: Exchange; symbol: string; quote: string; oiUnit: string; volumeUnit: string; series: Series }
type Event = { instrument: string; time: number; side: 'long' | 'short'; price: number; quantity: number; usd: number | null }
type Research = { markets: Market[]; totals: Series; shares: Series; events: Event[]; change: number | null; step: number; unavailable: string[] }
type Ranking = {
  asset: string; oiUsd: number | null; oiCoverage: number; listed: number; oiChange: number | null
  changeCoverage: number; funding: number | null; volume: number | null; liquidations: number | null
  fundingCoverage: number; volumeCoverage: number; liquidationCoverage: number
}
type Sort = 'oiUsd' | 'oiChange' | 'funding' | 'volume' | 'liquidations'

const control = 'rounded-md border border-edge bg-panel px-3 py-2 text-sm'
const table = 'w-full whitespace-nowrap text-left text-sm'
const cell = 'px-3 py-2'
const muted = 'text-sm text-muted'
const colors = { binance: '#f5b942', kraken: '#ad9afe', hyperliquid: '#59d5bc' }
const cyan = '#5ddaf4'
const white = '#e2e8f0'
const number = new Intl.NumberFormat(undefined, { maximumSignificantDigits: 7 })
const signed = new Intl.NumberFormat(undefined, { maximumFractionDigits: 4, signDisplay: 'exceptZero' })
const usd = (value?: number | null) => value == null ? '—' : `$${compactFormat.format(value)}`
const pct = (value?: number | null) => value == null ? '—' : `${signed.format(value)}%`
const fmt = (value?: number | null) => value == null ? '—' : number.format(value)
const last = (series: Series, name: string) => series[name]?.at(-1)?.[1]
const label = (market: Market) => `${EXCHANGES[market.exchange]} · ${market.symbol}`

function seriesLine(series: Series, id: string, label: string, unit: string, color = cyan, options: Partial<Line> = {}): Line {
  return { id, label, unit, color, points: series[id] ?? [], ...options }
}

function listings(markets: Market[], key: string, unit: string, options: Partial<Line> = {}): Line[] {
  return markets.map(market => seriesLine(market.series, key, label(market), unit,
    colors[market.exchange], { id: `${market.id}:${key}`, ...options }))
}

function Coverage({ observed, listed }: { observed: number; listed: number }) {
  return observed > 0 && <small className="ml-1 text-muted" title="Listings with observations">({observed}/{listed})</small>
}

function Rankings({ data, range }: { data: Ranking[]; range: Range }) {
  const [sort, setSort] = useState<Sort>('oiUsd')
  const [desc, setDesc] = useState(true)
  const rows = useMemo(() => [...data].sort((a, b) => {
    const x = a[sort], y = b[sort]
    if (x == null || y == null) return Number(x == null) - Number(y == null)
    return (desc ? y - x : x - y) || a.asset.localeCompare(b.asset)
  }), [data, desc, sort])
  const columns: [Sort, string][] = [
    ['oiUsd', 'Open interest'], ['oiChange', 'OI change'], ['funding', 'Weighted funding APR'],
    ['volume', 'Volume'], ['liquidations', 'Liquidations'],
  ]
  return <>
    <p className={muted}>Tracked perpetuals only. Volume and liquidations sum available observations in the selected window.
      Open interest coverage counts priced listings. OI change compares listings observed at both ends.</p>
    <div className="overflow-x-auto rounded-xl border border-edge bg-panel">
      <table className={table}>
        <thead className="text-muted"><tr>
          <th className={cell} scope="col">Asset</th>
          {columns.map(([key, title]) => <th className={cell} scope="col" key={key}
            aria-sort={sort === key ? desc ? 'descending' : 'ascending' : 'none'}>
            <button type="button" className="hover:text-accent-text" onClick={() => {
              setSort(key)
              setDesc(sort === key ? !desc : true)
            }}>{title}{sort === key && (desc ? ' ↓' : ' ↑')}</button>
          </th>)}
          <th className={cell} scope="col">OI coverage</th>
        </tr></thead>
        <tbody>
          {rows.map(row => <tr key={row.asset} className="border-t border-edge">
            <th scope="row" className={cell}><Link className="text-accent-text hover:underline"
              to={`/crypto/derivatives?${new URLSearchParams({ asset: row.asset, range })}`}>{row.asset}</Link></th>
            <td className={cell}>{usd(row.oiUsd)}</td>
            <td className={cell}>{pct(row.oiChange)}{row.oiChange != null && <Coverage observed={row.changeCoverage} listed={row.listed} />}</td>
            <td className={cell}>{pct(row.funding)}<Coverage observed={row.fundingCoverage} listed={row.listed} /></td>
            <td className={cell}>{usd(row.volume)}<Coverage observed={row.volumeCoverage} listed={row.listed} /></td>
            <td className={cell}>{usd(row.liquidations)}<Coverage observed={row.liquidationCoverage} listed={row.listed} /></td>
            <td className={cell}>{row.oiCoverage}/{row.listed} listings</td>
          </tr>)}
          {!rows.length && <tr><td className={cell} colSpan={7}>No perpetuals are selected for collection.</td></tr>}
        </tbody>
      </table>
    </div>
  </>
}

function OpenInterest({ data }: { data: Research }) {
  return <>
    <Chart title="Open interest and price" note="One-sided USD open interest and the median covered perpetual close."
      lines={[
        seriesLine(data.totals, 'oiUsd', 'Covered open interest', 'USD', cyan, { step: data.step }),
        seriesLine(data.totals, 'price', 'Median close', 'USD', white, { axis: 'right', step: data.step }),
      ]} />
    <Chart title="Open interest by listing" lines={listings(data.markets, 'oiUsd', 'USD', { step: data.step })} />
    <Chart title="Share of observed open interest" note="Denominator includes the listings priced in each interval."
      lines={Object.entries(data.shares).map(([key, points]) => ({
        id: key, label: EXCHANGES[key as Exchange], points, unit: '%', color: colors[key as Exchange], step: data.step,
      }))} />
    <Chart title="Open interest change per interval" note="USD changes include price moves. Each comparison uses the listings observed in both intervals."
      lines={[seriesLine(data.totals, 'oiChange', 'Change in USD OI', '%', cyan, { kind: 'bar' })]} />
    {[...new Set(data.markets.map(market => market.oiUnit))].filter(Boolean).map(unit =>
      <Chart key={unit} title={`Native open interest · ${unit}`}
        note="Venue-reported quantities. Hyperliquid reports both sides, which are halved for the USD comparison."
        lines={listings(data.markets.filter(market => market.oiUnit === unit), 'oiNative', unit, { step: data.step })} />)}
  </>
}

function Funding({ data }: { data: Research }) {
  return <>
    <Chart title="Annualized settled funding" note="Simple APR calculated from each settlement interval. Positive rates mean longs pay shorts."
      lines={[
        ...listings(data.markets, 'annualFunding', '%'),
        seriesLine(data.totals, 'weightedFunding', 'OI-weighted APR', '%', white, { step: data.step }),
      ]} />
    <Chart title="Settled funding per payment" lines={listings(data.markets, 'funding', '%', { kind: 'bar' })} />
    <Chart title="Cumulative settled funding" note="Sum of observed payments in the selected range."
      lines={listings(data.markets, 'cumulative', '%')} />
    <Chart title="Predicted or indicated funding" note="Published estimates per funding interval, shown separately from settled funding."
      lines={listings(data.markets, 'predictedFunding', '%')} />
    <div className="overflow-x-auto rounded-xl border border-edge bg-panel">
      <table className={table}>
        <caption className="p-3 text-left font-semibold">Funding extremes within selected history</caption>
        <thead className="text-muted"><tr>
          {['Listing', 'Latest APR', 'Minimum APR', 'Maximum APR', 'Latest percentile', 'Settlements'].map(value =>
            <th scope="col" className={cell} key={value}>{value}</th>)}
        </tr></thead>
        <tbody>{data.markets.map(market => {
          const values = market.series.annualFunding?.map(point => point[1]) ?? []
          const latest = values.at(-1)
          const prior = values.slice(0, -1)
          const percentile = latest === undefined || !prior.length ? null
            : 100 * prior.reduce((count, value) => count + (value < latest ? 1 : value === latest ? .5 : 0), 0) / prior.length
          return <tr className="border-t border-edge" key={market.id}>
            <th scope="row" className={cell}>{label(market)}</th>
            <td className={cell}>{pct(latest)}</td><td className={cell}>{pct(values.length ? Math.min(...values) : null)}</td>
            <td className={cell}>{pct(values.length ? Math.max(...values) : null)}</td>
            <td className={cell}>{pct(percentile)}</td><td className={cell}>{values.length}</td>
          </tr>
        })}</tbody>
      </table>
    </div>
  </>
}

function sumSide(markets: Market[], key: string): Point[] {
  const buckets = new Map<number, number>()
  for (const market of markets) {
    for (const [t, amount] of market.series[key] ?? []) buckets.set(t, (buckets.get(t) ?? 0) + amount)
  }
  return [...buckets].sort(([a], [b]) => a - b)
}

function Liquidations({ data }: { data: Research }) {
  const sides: Line[] = ['Long', 'Short'].map(side => ({
    id: side, label: `${side} liquidations`, points: sumSide(data.markets, `liquidation${side}`),
    color: side === 'Long' ? '#fb7185' : '#59d5bc', unit: 'USD', kind: 'bar', factor: side === 'Long' ? -1 : 1,
  }))
  const markets = new Map(data.markets.map(market => [market.id, market]))
  return <>
    <Chart title="Observed long and short liquidations"
      note="Binance publishes sampled forced orders. Kraken contributes public trade events from intervals without a usable five-minute report for that listing."
      lines={sides} />
    <Chart title="Long liquidation events by listing" lines={listings(data.markets, 'liquidationLong', 'USD', { kind: 'bar' })} />
    <Chart title="Short liquidation events by listing" lines={listings(data.markets, 'liquidationShort', 'USD', { kind: 'bar' })} />
    <Chart title="Exchange-reported historical liquidation totals"
      note="Kraken publishes combined long and short volume. The table below includes observed fills from reported intervals."
      lines={listings(data.markets, 'liquidationTotal', 'USD', { kind: 'bar' })} />
    <div className="overflow-x-auto rounded-xl border border-edge bg-panel">
      <table className={table}>
        <caption className="p-3 text-left font-semibold">Latest observed liquidation events</caption>
        <thead className="text-muted"><tr>{['Time', 'Listing', 'Position', 'Fill price', 'Size', 'USD value'].map(value =>
          <th key={value} scope="col" className={cell}>{value}</th>)}</tr></thead>
        <tbody>
          {data.events.map((event, index) => {
            const market = markets.get(event.instrument)
            return <tr key={index} className="border-t border-edge">
              <td className={cell}>{utcMinute(event.time)}</td><td className={cell}>{market ? label(market) : event.instrument}</td>
              <td className={cell}>{event.side}</td><td className={cell}>{fmt(event.price)} {market?.quote}</td>
              <td className={cell}>{fmt(event.quantity)} {market?.volumeUnit}</td><td className={cell}>{usd(event.usd)}</td>
            </tr>
          })}
          {!data.events.length && <tr><td className={cell} colSpan={6}>No side-resolved events observed in this range.</td></tr>}
        </tbody>
      </table>
    </div>
  </>
}

function Positioning({ data }: { data: Research }) {
  const { markets, totals, step } = data
  return <>
    <Chart title="Long / short account ratio" note="Values above 1 indicate more long accounts than short accounts."
      lines={listings(markets, 'accountRatio', 'ratio')} />
    <Chart title="Top trader account ratio" note="Cohort definitions vary by exchange." lines={listings(markets, 'topAccounts', 'ratio')} />
    <Chart title="Top trader position ratio" lines={listings(markets, 'topPositions', 'ratio')} />
    {markets.some(market => market.series.topOiNative?.length) &&
      [...new Set(markets.filter(market => market.series.topOiNative?.length).map(market => market.oiUnit))].map(unit =>
        <Chart key={unit} title={`Top cohort open interest · ${unit}`}
          lines={listings(markets.filter(market => market.oiUnit === unit), 'topOiNative', unit)} />)}
    <Chart title="Taker buy / sell imbalance" note="(Buy volume − sell volume) ÷ total observed taker volume. Hyperliquid live volume covers received trades."
      lines={listings(markets, 'takerImbalance', '%', { kind: 'bar' })} />
    <Chart title="Reported taker buy / sell ratio" note="Useful for earlier Binance Vision dates when only ratios were published."
      lines={listings(markets, 'takerRatio', 'ratio')} />
    {[...new Set(markets.map(market => market.volumeUnit))].filter(Boolean).map(unit => {
      const covered = markets.filter(market => market.volumeUnit === unit)
      return <Chart key={unit} title={`Taker buys and sells · ${unit}`} lines={[
        ...listings(covered, 'takerBuy', unit, { kind: 'bar' }).map(line => ({ ...line, label: `${line.label} buys` })),
        ...listings(covered, 'takerSell', unit, { kind: 'bar', factor: -1 }).map(line => ({ ...line, label: `${line.label} sells` })),
      ]} />
    })}
    <Chart title="Spot–perpetual traded basis" note="Same-venue, same-quote closes from the same UTC minute."
      lines={listings(markets, 'basis', 'bp')} />
    {[...new Set(markets.map(market => market.quote))].map(quote => {
      const covered = markets.filter(market => market.quote === quote)
      return <Chart key={quote} title={`Mark and index prices · ${quote}`} lines={[
        ...listings(covered, 'mark', quote).map(line => ({ ...line, label: `${line.label} mark` })),
        ...listings(covered, 'index', quote).map(line => ({ ...line, label: `${line.label} index` })),
      ]} />
    })}
    <Chart title="Perpetual funding premium index" lines={listings(markets, 'premium', 'bp')} />
    <Chart title="Mark versus index premium" note="Mark price divided by the exchange’s reference index, expressed as basis points above or below parity."
      lines={listings(markets, 'markPremium', 'bp')} />
    <Chart title="Traded volume and price" note="USD volume uses observed traded quantities and candle prices."
      lines={[
        ...listings(markets, 'volume', 'USD', { kind: 'bar' }),
        seriesLine(totals, 'price', 'Median close', 'USD', white, { axis: 'right', step }),
      ]} />
    <Chart title="Funding and open interest" lines={[
      seriesLine(totals, 'weightedFunding', 'OI-weighted funding APR', '%', cyan, { step }),
      seriesLine(totals, 'oiUsd', 'Open interest', 'USD', white, { axis: 'right', step }),
    ]} />
  </>
}

const panels = { interest: OpenInterest, funding: Funding, liquidations: Liquidations, positioning: Positioning }
function ResearchPanels({ data, view, change }: { data: Research; view: View; change: number | null }) {
  const Panel = panels[view]
  return <>
    <dl className="grid gap-3 rounded-xl border border-edge bg-panel p-4 sm:grid-cols-4">
      <div><dt className={muted}>Latest observed OI</dt><dd className="font-mono">{usd(last(data.totals, 'oiUsd'))}</dd></div>
      <div><dt className={muted}>OI change in range</dt><dd className="font-mono">{pct(change)}</dd></div>
      <div>
        <dt className={muted}>OI coverage at last sample</dt>
        <dd className="font-mono">{last(
          data.totals,
          'oiCoverage'
        ) ?? 0}/{data.markets.length} listings</dd>
      </div>
      <div>
        <dt className={muted}>Listings in latest weighted funding</dt>
        <dd className="font-mono">{last(
          data.totals,
          'fundingCoverage'
        ) ?? 0}/{data.markets.length}</dd>
      </div>
    </dl>
    <details className="rounded-xl border border-edge bg-panel p-3 text-sm">
      <summary className="cursor-pointer">Listing coverage and latest observations</summary>
      <div className="overflow-x-auto">
        <table className={table}>
          <thead className="text-muted"><tr>
            {['Listing', 'USD OI', 'Settled funding', 'Positioning', 'Liquidation data'].map(title =>
              <th className={cell} scope="col" key={title}>{title}</th>)}
          </tr></thead>
          <tbody>{data.markets.map(market => {
            const oi = market.series.oiUsd?.at(-1)
            const funded = market.series.funding?.at(-1)
            const hasTotal = Boolean(market.series.liquidationTotal?.length)
            const hasEvents = Boolean(data.events.some(event => event.instrument === market.id)
              || market.series.liquidationLong?.length || market.series.liquidationShort?.length)
            return <tr className="border-t border-edge" key={market.id}>
              <th className={cell} scope="row"><Link className="text-accent-text hover:underline" to={instrumentLink(market.id)}>{label(market)}</Link></th>
              <td className={cell}>{oi ? `${usd(oi[1])} · ${utcMinute(oi[0])}` : '—'}</td>
              <td className={cell}>{funded ? `${pct(funded[1])} · ${utcMinute(funded[0])}` : '—'}</td>
              <td className={cell}>{[market.series.accountRatio?.length ? 'Accounts' : '',
                market.series.topAccounts?.length ? 'Top traders' : '',
                market.series.takerBuy?.length ? 'Taker flow' : ''].filter(Boolean).join(' · ') || '—'}</td>
              <td className={cell}>{[hasTotal ? 'Historical totals' : '', hasEvents ? 'Observed events' : ''].filter(Boolean).join(' · ')
                || (market.exchange === 'hyperliquid' ? 'No imported Hyperliquid events' : 'No observations in this range')}</td>
            </tr>
          })}</tbody>
        </table>
      </div>
    </details>
    <Panel data={data} />
  </>
}

export default function DerivativesPage({ defaultAsset, defaultView = 'interest' }: { defaultAsset?: string; defaultView?: View }) {
  const [params, setParams] = useSearchParams()
  const asset = params.get('asset') || defaultAsset
  const instrument = params.get('instrument')
  const target = instrument || asset
  const requested = params.get('range') as Range | null
  const range = requested && Object.hasOwn(RANGES, requested) ? requested : '1d'
  const requestedView = params.get('view') as View | null
  const view = requestedView && Object.hasOwn(views, requestedView) ? requestedView : defaultView
  const query = new URLSearchParams({ range, ...(instrument ? { instrument } : asset ? { asset } : {}) })
  const { data, error } = useCryptoPoll<Research | { rankings: Ranking[]; unavailable: string[] }>(`derivatives?${query}`, target ? 30_000 : 60_000, 95_000)
  function changeParam(key: 'range' | 'view', value: string) {
    const next = new URLSearchParams(params)
    next.set(key, value)
    setParams(next)
  }
  const instrumentTitle = instrument?.split(':').at(-1)
  return <div className="space-y-4">
    <Link className="text-sm text-accent-text hover:underline" to={target ? `/crypto/derivatives?range=${range}` : '/crypto'}>
      {target ? '‹ Derivatives market overview' : '‹ Crypto markets'}
    </Link>
    <PageHeader eyebrow="Crypto" title={target ? `${instrumentTitle || asset} derivatives` : 'Derivatives market overview'}
      subtitle="Binance, Kraken and Hyperliquid perpetual markets"
      actions={<label className="flex items-center gap-2 text-sm">Range
        <select className={control} value={range} onChange={event => changeParam('range', event.target.value)}>
          {Object.entries(RANGES).map(([key, title]) => <option key={key} value={key}>{title}</option>)}
        </select>
      </label>} />
    {target && <nav aria-label="Derivatives research" className="flex flex-wrap gap-2">
      {Object.entries(views).map(([key, title]) => <button key={key} type="button" className={`${control} ${key === view ? 'border-accent text-accent-text' : ''}`}
        aria-pressed={key === view} onClick={() => changeParam('view', key)}>{title}</button>)}
      {instrument && <>
        <Link className={control} to={instrumentLink(instrument)}>Instrument prices</Link>
        <Link className={control} to={`/crypto/flow?${new URLSearchParams({ instrument })}`}>Order flow</Link>
      </>}
      {!instrument && asset && ['BTC', 'ETH', 'HYPE'].includes(asset) && <>
        <Link className={control} to={`/crypto/${asset.toLowerCase()}/prices`}>Price comparison</Link>
        <Link className={control} to={`/crypto/${asset.toLowerCase()}/flow`}>Order flow</Link>
        {(asset === 'BTC' || asset === 'ETH') && <Link className={control} to={`/crypto/options?asset=${asset}`}>Options</Link>}
      </>}
    </nav>}
    {data ? 'rankings' in data ? <Rankings data={data.rankings} range={range} />
      : <ResearchPanels data={data} view={view} change={data.change} />
      : error ? <CryptoError message={error} />
        : <LoadingState label="Loading derivatives observations…" />}
    {Boolean(data?.unavailable?.length) && <p role="status" className={muted}>
      Storage unavailable for {data?.unavailable.map(source => EXCHANGES[source as Exchange] ?? source).join(', ')}.
      Results reflect the available observations.
    </p>}
    {data && error && <CryptoError message="The latest refresh failed. Showing the previous result." />}
  </div>
}
