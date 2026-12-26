import { ChainAnalytics } from '../../components/options/ChainAnalytics'
import { Fragment, useState } from 'react'
import { Link } from 'react-router-dom'
import { commodityFuturesProducts, commodityOptionsPath } from '../../config/commodityOptions'
import { ErrorState, RefreshStatus, LoadingState } from '../../components/LoadingState.tsx'
import { PageHeader } from '../../components/PageHeader.tsx'
import { button, field, panel } from '../../components/ResearchControls.ts'
import { useApi } from '../../hooks/useApi.ts'
import { numberText, optionsResearch, percent, providerName, words, type ChainInstrument, type ChainListing, type ChainQuote, type ChainRequest } from '../../lib/optionsResearch.ts'

type Side = 'C' | 'P'
type Display = 'both' | Side
const columns: { label: string; value: (quote: ChainQuote | null) => string }[] = [
  { label: 'Bid', value: quote => numberText(quote?.bid, 2) },
  { label: 'Ask', value: quote => numberText(quote?.ask, 2) },
  { label: 'Last', value: quote => numberText(quote?.last, 2) },
  { label: 'IV', value: quote => percent(quote?.greeks?.implied_volatility) },
  { label: 'Delta', value: quote => numberText(quote?.greeks?.delta, 3) },
  { label: 'Gamma', value: quote => numberText(quote?.greeks?.gamma, 4) },
  { label: 'Theta', value: quote => numberText(quote?.greeks?.theta, 3) },
  { label: 'Vega', value: quote => numberText(quote?.greeks?.vega, 3) },
  { label: 'Volume', value: quote => numberText(quote?.volume, 0) },
  { label: 'OI', value: quote => numberText(quote?.open_interest, 0) }
]
const commodityChains = ['natural-gas', 'gold', 'silver', 'copper', 'corn', 'wheat', 'soybeans'] as const
const callColumns = [...columns.slice(3)].reverse().concat(columns.slice(0, 3))

function QuoteCells({ listing, side }: { listing?: ChainListing; side: Side }) {
  const quote = listing?.quote ?? null
  const reference = listing?.reference
  const hint = [
    reference && `${providerName(reference.provider)} ${reference.namespace}: ${reference.value}`,
    quote?.market_data && words(quote.market_data),
    quote?.indicative && 'Indicative',
    quote?.delay_minutes != null && `${quote.delay_minutes} min delay`,
    quote?.greeks?.source && `Greeks from ${quote.greeks.source}`,
    quote?.tick_at && `Tick received ${new Date(quote.tick_at).toLocaleString()}`
  ].filter(Boolean).join(' · ') || undefined
  return <>{(side === 'C' ? callColumns : columns).map(column =>
    <td className="px-2 py-1.5 text-right" title={hint} key={column.label}>{column.value(quote)}</td>)}</>
}

function ChainTable({ rows, display }: { rows: Map<string, Partial<Record<Side, ChainListing>>>; display: Display }) {
  const sides: Side[] = display === 'both' ? ['C', 'P'] : [display]
  const showCalls = sides.includes('C')
  const showPuts = sides.includes('P')
  const headings = (side: Side) => (side === 'C' ? callColumns : columns).map(column =>
    <th scope="col" title={column.label === 'OI' ? 'Open interest' : undefined}
      key={column.label} className="px-2 py-1.5 text-right">{column.label}</th>)
  return <div className="overflow-x-auto rounded-xl border border-edge bg-panel" role="region" aria-label="Options chain table" tabIndex={0}>
    <table className="w-full whitespace-nowrap text-xs">
      <colgroup span={display === 'both' ? columns.length : 1} />
      {display === 'both' && <colgroup />}
      <colgroup span={columns.length} />
      <thead className="border-b border-edge text-muted">
        {display === 'both' && <tr className="border-b border-edge bg-ink">
          <th scope="colgroup" colSpan={columns.length} className="px-2 py-1.5">Calls</th>
          <td className="border-x border-edge" />
          <th scope="colgroup" colSpan={columns.length} className="px-2 py-1.5">Puts</th>
        </tr>}
        <tr>
          {display === 'both' && headings('C')}
          <th scope="col" className="sticky left-0 z-10 border-x border-edge bg-ink px-3 py-1.5 text-right">Strike</th>
          {display === 'C' && headings('C')}
          {showPuts && headings('P')}
        </tr>
      </thead>
      <tbody className="font-mono tabular-nums">
        {[...rows].sort(([a], [b]) => Number(a) - Number(b)).map(([strike, quotes]) => <tr key={strike}
          className="border-b border-edge last:border-0 hover:bg-hover">
          {display === 'both' && <QuoteCells listing={quotes.C} side="C" />}
          <th scope="row" className="sticky left-0 z-10 border-x border-edge bg-ink px-3 py-1.5 text-right">{Number(strike).toLocaleString('en-US', { maximumFractionDigits: 8 })}</th>
          {display === 'C' && showCalls && <QuoteCells listing={quotes.C} side="C" />}
          {showPuts && <QuoteCells listing={quotes.P} side="P" />}
        </tr>)}
      </tbody>
    </table>
  </div>
}

function SelectedChain({ instrument, provider }: { instrument: ChainInstrument; provider: string }) {
  const [discoveryRevision, setDiscoveryRevision] = useState(0)
  const expiries = useApi(signal => optionsResearch.expirations(instrument.id, provider, signal), [instrument.id, provider], { refreshKey: discoveryRevision })
  const [picked, setPicked] = useState('')
  const [low, setLow] = useState<string>()
  const [high, setHigh] = useState<string>()
  const [display, setDisplay] = useState<Display>('both')
  const [request, setRequest] = useState<ChainRequest | null>(null)
  const [revision, setRevision] = useState(0)
  const snapshot = useApi(signal => request ? optionsResearch.chain(request, signal) : Promise.resolve(null), [JSON.stringify(request)], { refreshKey: revision, retainOnError: true })
  const choices = expiries.data?.expirations ?? []
  const choice = picked || (choices[0] ? `${choices[0].date}|${choices[0].series}` : '')
  const price = expiries.data?.reference_price
  const min = low ?? (price != null ? String(Math.floor(price * 0.95 * 100) / 100) : '')
  const max = high ?? (price != null ? String(Math.ceil(price * 1.05 * 100) / 100) : '')
  const canLoad = choice && min !== '' && max !== '' && Number(min) <= Number(max)
  const rows = new Map<string, Partial<Record<Side, ChainListing>>>()
  const contracts = request && !snapshot.loading ? snapshot.data?.contracts ?? [] : []
  for (const listing of contracts) {
    const { contract } = listing
    const key = String(Number(contract.strike))
    const row = rows.get(key) ?? {}
    row[contract.right] = listing
    rows.set(key, row)
  }
  const terms = contracts[0]?.contract
  const feeds = [...new Set(contracts.flatMap(({ quote }) => quote
    ? [quote.market_data ? words(quote.market_data) : 'Feed type unavailable', ...(quote.indicative ? ['indicative'] : [])]
    : []))]
  const issues = request && !snapshot.loading ? snapshot.data?.issues : undefined
  const twoSided = contracts.filter(({ quote }) => quote?.bid != null && quote.ask != null).length
  const iv = contracts.filter(({ quote }) => quote?.greeks?.implied_volatility != null).length
  const greeks = contracts.filter(({ quote }) => {
    const values = quote?.greeks
    return values != null && [values.delta, values.gamma, values.theta, values.vega].every(value => value != null)
  }).length
  const oi = contracts.filter(({ quote }) => quote?.open_interest != null).length

  return <div className="space-y-4">
    {expiries.loading && <LoadingState compact label="Discovering expirations…" />}
    {expiries.error && <p role="alert" className="text-sm text-negative">{expiries.error}</p>}
    {expiries.data?.status === 'unavailable' && <p role="status" className="text-sm text-amber">
      {providerName(provider)} expiration discovery is unavailable. {expiries.data.issues?.join(' · ')}
    </p>}
    {!expiries.loading && (expiries.error || expiries.data?.status === 'unavailable') &&
      <button type="button" className={button} onClick={() => setDiscoveryRevision(value => value + 1)}>Retry expirations</button>}
    {expiries.data?.status === 'empty' && <p className="text-sm text-muted">The provider returned no upcoming expirations.</p>}
    {choices.length > 0 && <form className={`${panel} space-y-3`} onSubmit={event => {
      event.preventDefault()
      if (!canLoad) return
      const [expiry, series] = choice.split('|')
      setRequest({ instrument: instrument.id, provider, expiry, series, minStrike: min, maxStrike: max })
      setRevision(value => value + 1)
    }}>
      <div className="flex flex-wrap items-end gap-3">
        <label className="grid min-w-0 max-w-full gap-1 text-xs text-muted">Expiration / series
          <select className={`${field} min-w-0 max-w-full`} value={choice} onChange={event => {
            setPicked(event.target.value)
            setRequest(null)
          }}>
            {choices.map(({ date, series }) => <option value={`${date}|${series}`} key={`${date}|${series}`}>{date} · {series}</option>)}
          </select>
        </label>
        <label className="grid gap-1 text-xs text-muted">Minimum strike
          <input required min="0" max="100000000" step="any" type="number" className={`${field} w-32`} value={min}
            onChange={event => {
              setLow(event.target.value)
              setRequest(null)
            }} />
        </label>
        <label className="grid gap-1 text-xs text-muted">Maximum strike
          <input required min="0" max="100000000" step="any" type="number" className={`${field} w-32`} value={max}
            onChange={event => {
              setHigh(event.target.value)
              setRequest(null)
            }} />
        </label>
        <button type="submit" className={button} disabled={!canLoad || Boolean(request && (snapshot.loading || snapshot.refreshing))}>
          {request && snapshot.loading ? 'Loading chain…' : snapshot.refreshing ? 'Refreshing chain…' : request ? 'Refresh chain' : 'Load chain'}
        </button>
      </div>
      {price != null && <p className="text-xs text-muted">
        Reference close {numberText(price, 2)} {instrument.currency} · {expiries.data?.price_day}
        {expiries.data?.price_source && ` · ${providerName(expiries.data.price_source.provider)}`}
      </p>}
    </form>}
    {request && snapshot.loading && <LoadingState compact label="Collecting option quotes…" />}
    {request && snapshot.error && !snapshot.data && <ErrorState message={snapshot.error} context={`${instrument.symbol} · ${provider}`} retry={() => setRevision(n => n + 1)} />}
    {request && snapshot.data && <Fragment>
      <RefreshStatus refreshing={snapshot.refreshing} error={snapshot.error} context={`${instrument.symbol} · ${provider}`} retry={() => setRevision(n => n + 1)} />
      {snapshot.data.status !== 'ok' && <p role="status" className="text-sm text-amber">
        {snapshot.data.status === 'partial' ? 'Partial chain snapshot.' : snapshot.data.status === 'empty'
          ? 'No listed contracts matched the selected expiry, series and strikes.' : snapshot.data.status === 'unsupported'
            ? 'The provider does not support this contract selection.' : 'The requested chain is unavailable.'}
        {issues?.length ? ` ${issues.join(' · ')}` : ''}
      </p>}
      {contracts.length > 0 && <p className="text-xs text-muted">
        Of {contracts.length} listed contracts, {twoSided} have both bid and ask, {iv} have IV, {greeks} have delta, gamma, theta and vega,
        and {oi} have open interest. A dash indicates missing data.
      </p>}
      {snapshot.data.analytics && <ChainAnalytics analytics={snapshot.data.analytics} />}
      {rows.size > 0 && <>
        <div className="flex flex-wrap items-end justify-between gap-3">
          <p className="text-xs text-muted">
            {providerName(provider)} · {request.series} · {request.expiry} · {contracts.length} contracts
            {terms && ` · ${terms.venue} · ${terms.quote_currency} · Multiplier ${terms.multiplier}`}
            {snapshot.data.captured_at && ` · Captured ${new Date(snapshot.data.captured_at).toLocaleString()}`}
            {!!feeds.length && ` · ${feeds.join(', ')}`}
          </p>
          <label className="grid gap-1 text-xs text-muted">Show sides
            <select className={field} value={display} onChange={event => setDisplay(event.target.value as Display)}>
              <option value="both">Calls and puts</option><option value="C">Calls</option><option value="P">Puts</option>
            </select>
          </label>
        </div>
        <ChainTable rows={rows} display={display} />
      </>}
    </Fragment>}
  </div>
}

export default function OptionChains() {
  const { data, error, loading } = useApi(optionsResearch.chainInstruments)
  const [id, setId] = useState('')
  const [provider, setProvider] = useState('')
  const instruments = [...(data?.instruments ?? [])].sort((a, b) => a.symbol.localeCompare(b.symbol))
  const selected = instruments.find(item => item.id === id)
  const source = selected?.providers.includes(provider) ? provider : selected?.providers[0]
  return <div className="space-y-4">
    <PageHeader eyebrow="Options" title="Option Chains" subtitle="Inspect read-only quotes for reviewed option listings." />
    <p className="text-sm text-muted">Broker snapshots on this page are temporary. Stored volatility history has its own capture coverage.</p>
    <nav aria-label="Stored futures option chains" className="flex flex-wrap gap-x-4 gap-y-1 text-sm">
      {commodityChains.map(market => <Link className="text-accent-text hover:underline" key={market} to={commodityOptionsPath(market)}>
        {commodityFuturesProducts[market]} options
      </Link>)}
    </nav>
    {loading && <LoadingState compact label="Loading optionable instruments…" />}
    {error && <p role="alert" className="text-sm text-negative">{error}</p>}
    {data && !instruments.length && <p className="text-sm text-muted">No option-chain listings have been configured.</p>}
    {!!instruments.length && <div className="flex flex-wrap items-end gap-3">
      <label className="grid min-w-0 max-w-full gap-1 text-xs text-muted">Instrument
        <select className={`${field} min-w-0 max-w-full`} value={id} onChange={event => {
          setId(event.target.value)
          setProvider('')
        }}>
          <option value="">Select an instrument</option>
          {instruments.filter(item => item.providers.length).map(item =>
            <option key={item.id} value={item.id}>{item.symbol} · {item.name}</option>)}
        </select>
      </label>
      {source && selected && <label className="grid gap-1 text-xs text-muted">Provider
        <select className={field} value={source} onChange={event => setProvider(event.target.value)}>
          {selected.providers.map(name => <option key={name} value={name}>{providerName(name)}</option>)}
        </select>
      </label>}
    </div>}
    {source && selected && <SelectedChain key={`${selected.id}/${source}`} instrument={selected} provider={source} />}
  </div>
}
