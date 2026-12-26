import { useEffect, useMemo, useState } from 'react'
import { ErrorState, LoadingState } from '../../components/LoadingState'
import { useApi } from '../../hooks/useApi'
import { EXCHANGES, getCrypto } from '../../lib/cryptoMarketData'
import { day, number, iso } from './depthViewport'
import AggregateDepthChart, { locateCluster, useAggregateRaster, type AggregateResponse, type Book, type Cell, type Frame, type Hover, type Listing } from './AggregateDepthChart'

const control = 'rounded-md border border-edge bg-panel px-2 py-1.5 text-sm'
// Retained books often reach only a few basis points from midprice.
// A price bucket must stay narrower than that, so it depends on the asset. Others start in basis points.
const RELATIVE_BUCKET = '1'
const PRICE_BUCKET: Record<string, string | undefined> = { BTC: '5', ETH: '0.2' }
// Hyperliquid books are retained about every 18 seconds.
const DEFAULT_FRESHNESS = '20000'
const DEFAULT_VENUES = ['binance', 'kraken', 'hyperliquid']
const MARKETS = { spot: 'Spot', perp: 'Perpetual', future: 'Dated futures' } as Record<string, string>
const STATUS: Record<string, string> = {
  included: 'Included', unavailable: 'No observation', stale: 'Stale', exchange_clock: 'Exchange clock out of bounds', no_exchange_time: 'Age unknown, not used',
  continuity_unverified: 'Legacy sample excluded', missing_usd_rate: 'USD conversion unavailable',
  missing_reference: 'Reference unavailable', disconnected_or_uninitialized: 'Disconnected or initializing',
  not_collected_live: 'Unsubscribed', collector_unavailable: 'Collector unavailable',
}
const venue = (exchange: string) => EXCHANGES[exchange as keyof typeof EXCHANGES] ?? exchange
const listingName = (item: Listing) => `${venue(item.exchange)} · ${item.symbol} · ${MARKETS[item.market]}`
const fmt = (value?: number | null) => value == null ? '—' : number.format(value)
const age = (value?: number | null) => value == null ? '—' : `${fmt(value / 1000)} s`
const stamp = (value: number) => iso(value).replace('T', ' ').replace('Z', ' UTC')
const path = (params: string) => `depth-aggregate?${params}`
const page = (params: string, view: string, extra: Record<string, string> = {}) =>
  path(new URLSearchParams([...new URLSearchParams(params), ['view', view], ...Object.entries(extra)]).toString())

function listOptions(event: React.ChangeEvent<HTMLSelectElement>) {
  return Array.from(event.target.selectedOptions, option => option.value).filter(Boolean)
}

async function historyPage(url: string, signal: AbortSignal) {
  for (const delay of [0, 500, 1500, 3000, 5000]) {
    if (delay) await new Promise(resolve => setTimeout(resolve, delay))
    signal.throwIfAborted()
    try {
      return await getCrypto<AggregateResponse>(url, signal)
    } catch (error) {
      if (!(error instanceof Error) || !error.message.includes('queries are busy') || delay === 5000) throw error
    }
  }
  throw new Error('Crypto history is unavailable.')
}

type Timeline = {
  frames: (Frame | undefined)[]; start: number; step: number; loaded: number
  listings: Listing[]; error?: string
}

function LiveTimeline({ request, unit, width, relative, clusters }: ChartProps) {
  const [timeline, setTimeline] = useState<Timeline>()
  useEffect(() => {
    const controller = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    const poll = async () => {
      if (!document.hidden) {
        try {
          const result = await getCrypto<AggregateResponse>(page(request, 'live'), AbortSignal.any([controller.signal, AbortSignal.timeout(30_000)]))
          if (controller.signal.aborted) return
          const frame = result.frames[0]
          const step = 5000
          const end = Math.floor(frame.at / step) * step
          const start = end - 59 * step
          setTimeline(previous => {
            const frames = Array.from({ length: 60 }, (_, column) => {
              const old = previous && (start + column * step - previous.start) / step
              return old != null && previous?.frames[old]
            }).map(value => value || undefined)
            frames[59] = frame
            return { frames, start, step, loaded: frames.filter(Boolean).length, listings: result.listings }
          })
        } catch (error) {
          if (!controller.signal.aborted) setTimeline(prev => ({
            ...(prev ?? { frames: [], start: 0, step: 5000, loaded: 0, listings: [] }),
            error: error instanceof Error ? error.message : String(error),
          }))
        }
      }
      if (!controller.signal.aborted) timer = setTimeout(poll, 4000)
    }
    void poll()
    return () => {
      controller.abort()
      clearTimeout(timer)
    }
  }, [request])
  if (!timeline) return <LoadingState compact label="Loading validated live books" />
  return <TimelineChart {...{ unit, width, relative, clusters, timeline }} live />
}

function HistoryTimeline({ request, unit, width, relative, clusters, end, duration, recorded }: ChartProps & {
  end: number; duration: number; recorded: boolean
}) {
  const step = recorded ? 5000 : Math.max(30_000, Math.ceil(duration / 120 / 30_000) * 30_000)
  const columns = Math.ceil(duration / step)
  const last = recorded ? Math.floor(end / step) * step : Math.floor((end + 1) / step) * step - 1
  const start = last - columns * step + 1
  const [timeline, setTimeline] = useState<Timeline>(() => ({
    frames: Array(columns), start, step, loaded: 0, listings: [],
  }))
  const [retry, setRetry] = useState(0)
  useEffect(() => {
    const controller = new AbortController()
    const load = async () => {
      const frames: (Frame | undefined)[] = Array.from({ length: columns })
      let listings: Listing[] = []
      let loaded = 0
      try {
        for (let right = columns; right > 0; right -= 16) {
          const count = Math.min(16, right)
          const at = last - (columns - right) * step
          const result = await historyPage(page(request, 'history', {
            at: String(at), step: String(step), count: String(count), detail: '1', recorded: recorded ? '1' : '0',
          }), controller.signal)
          if (controller.signal.aborted) return
          listings = result.listings
          result.frames.forEach((frame, index) => {
            frames[right - count + index] = frame
          })
          loaded += count
          setTimeline({ frames: [...frames], start, step, loaded, listings })
        }
      } catch (error) {
        if (!controller.signal.aborted) setTimeline({
          frames, start, step, loaded, listings,
          error: error instanceof Error ? error.message : String(error),
        })
      }
    }
    const timer = setTimeout(load, 250)
    return () => {
      clearTimeout(timer)
      controller.abort()
    }
  }, [request, columns, last, step, start, recorded, retry])
  return <>
    {timeline.loaded === 0 && !timeline.error && <LoadingState compact label="Loading the newest historical cutoffs" />}
    <TimelineChart {...{ unit, width, relative, clusters, timeline }} />
    {timeline.error && <button className={control} onClick={() => {
      setTimeline(current => ({ ...current, error: undefined }))
      setRetry(value => value + 1)
    }}>Retry history</button>}
  </>
}

type ChartProps = {
  request: string; unit: 2 | 3; width: number; relative: boolean; clusters: boolean
}

function TimelineChart({ unit, width, relative, clusters, timeline, live = false }: Omit<ChartProps, 'request'> & {
  timeline: Timeline; live?: boolean
}) {
  const [hover, setHover] = useState<Hover>()
  const latest = timeline.frames.reduce((last, frame, index) => frame ? index : last, -1)
  const column = hover?.column ?? latest
  const frame = timeline.frames[column]
  const raster = useAggregateRaster(timeline.frames, timeline.start, timeline.step, width, relative, unit, clusters)
  const bucket = hover?.bucket
  const cells = frame?.cells
  const near = cells?.filter(cell => bucket != null
    && Math.floor((cell[1] - raster.low) / raster.stride) === Math.floor((bucket - raster.low) / raster.stride))
    .sort((a, b) => b[unit] - a[unit])
  const focused = near?.length ? near : undefined
  const candidates = useMemo(() => cells ? [...cells].sort((a, b) => b[unit] - a[unit]).slice(0, 8) : [], [cells, unit])
  return <div className="space-y-3">
    {timeline.error && <ErrorState message={timeline.error} />}
    {timeline.frames.length > 0 && <AggregateDepthChart raster={raster} bucket={width} onInspect={setHover} />}
    <div className="flex flex-wrap gap-3 text-xs text-muted">
      <span className="text-cyan">■ Bid</span><span className="text-amber">■ Ask</span>
      <span>━ {relative ? 'Own mid (0 bps)' : 'Reference midpoint'}</span>
      <span>Amber top edge marks partial coverage</span>
      <span>{relative ? 'Distance in bps' : 'Price in USD'} · {unit === 2 ? 'Base quantity' : 'USD notional'}</span>
      {raster.stride > 1 && <span>Display rows span {raster.stride} buckets and show the strongest bucket per side. Hover to inspect exact buckets.</span>}
    </div>
    {!live && <p className="text-xs text-muted" role="status">
      {timeline.loaded}/{timeline.frames.length} cutoff snapshots loaded · {timeline.step / 1000}s spacing · UTC
      {timeline.loaded > 0 && ` · ${timeline.frames.filter(row => row?.included).length} with usable books`}
    </p>}
    {latest >= 0 && <label className="flex flex-wrap items-center gap-2 text-sm">Inspect time
      <input type="range" min={0} max={Math.max(1, timeline.frames.length - 1)}
        value={Math.max(0, column)} onChange={event => setHover({ column: Number(event.target.value) })} />
      {live && hover && <button className={control} onClick={() => setHover(undefined)}>Latest</button>}
    </label>}
    {!frame && latest >= 0 && <p className="text-sm text-muted">This cutoff is still loading or has no live sample.</p>}
    {frame && <>
      <p className="text-sm">
        {stamp(frame.at)} · {frame.included}/{timeline.listings.length} books included
        {frame.reference != null && ` · Reference $${fmt(frame.reference)}`}
        {frame.partial && <strong className="ml-2 text-amber">Partial aggregation</strong>}
      </p>
      {frame.included > 0 && <p className="text-sm">
        Bid {fmt(frame.totals[0][0])} {timeline.listings[0]?.base} / ${fmt(frame.totals[0][1])}
        {' · '}Ask {fmt(frame.totals[1][0])} {timeline.listings[0]?.base} / ${fmt(frame.totals[1][1])}
      </p>}
      {frame.books && <>
        <CoverageTable books={frame.books ?? []} listings={timeline.listings} history={timeline.frames} live={live} />
        {frame.references?.length ? <p className="text-xs text-muted">
          Reference inputs · {frame.references.map(book => `${book.id} (${STATUS[book.status] ?? book.status})`).join(' · ')}
        </p> : null}
        {bucket != null && !focused?.length && <p className="text-xs text-muted">
          Covered listings at the hovered bucket · {frame.books?.filter(book => book.coverage?.some(bounds =>
            bounds[1] >= bucket * width && bounds[0] < (bucket + 1) * width)).map(book => book.id).join(', ') || 'None'}
        </p>}
        {focused && focused.length > 8 && <p className="text-xs text-muted">Showing the eight largest buckets in this display row.</p>}
        <Contributions frame={frame} cells={(focused ?? candidates).slice(0, 8)} exact={Boolean(focused)}
          listings={timeline.listings} width={width} unit={unit} clusters={clusters} threshold={raster.threshold} />
      </>}
    </>}
  </div>
}

function CoverageTable({ books, listings, history, live }: { books: Book[]; listings: Listing[]; history: (Frame | undefined)[]; live: boolean }) {
  const retained = history.filter(Boolean).length
  return <div className="overflow-x-auto">
    <table className="w-full text-left text-xs [&_td]:px-2 [&_td]:py-1 [&_th]:px-2">
      <thead><tr>{['Listing', 'Status / evidence', 'Receipt / exchange age', 'Bid / ask levels', 'Depth from mid', 'USD/quote', 'Included cutoffs'].map(label =>
        <th key={label} scope="col">{label}</th>)}</tr></thead>
      <tbody>{books.map((book, index) => {
        const included = history.flatMap(row => row?.statuses[index] === 'included' ? [row.at] : [])
        return <tr key={book.id} className="border-t border-edge">
        <td>{listingName(listings[index])}</td><td>{STATUS[book.status] ?? book.status.replaceAll('_', ' ')}{book.source && ` · ${book.source.replaceAll('_', ' ')}`}</td>
        <td>{age(book.age_ms)} / {age(book.event_age_ms)}</td>
        <td>{book.levels?.join(' / ') ?? '—'}</td>
        <td>{book.distance_bps?.map(fmt).join(' / ') ?? '—'}{book.distance_bps && ' bps'}</td>
        <td title={book.fx_instrument ?? undefined}>{fmt(book.quote_usd)}{book.fx_age_ms != null && ` · ${age(book.fx_age_ms)} old`}</td>
        <td>{included.length}/{retained}{!live && included.length > 0 && <span className="block text-muted">
          {iso(included[0]).slice(0, 10)} to {iso(included[included.length - 1]).slice(0, 10)} UTC
        </span>}</td>
      </tr>})}</tbody>
    </table>
  </div>
}

function Contributions({ frame, cells, exact, listings, width, unit, clusters, threshold }: {
  frame: Frame; cells: Cell[]; exact: boolean; listings: Listing[]; width: number; unit: 2 | 3; clusters: boolean; threshold: number
}) {
  if (!cells.length) return null
  return <div className="grid gap-2 md:grid-cols-2">
    {cells.map(cell => {
      const [side, bucket, base, usd, sources = []] = cell
      const low = bucket * width, high = low + width
      const cover = (book: Book) => book.coverage?.[side]
      const full = frame.books?.filter(book => {
        const bounds = cover(book)
        return bounds && bounds[0] <= low && bounds[1] >= high
      }).map(book => book.id)
      const edge = frame.books?.filter(book => {
        const bounds = cover(book)
        return bounds && bounds[1] >= low && bounds[0] < high && !full?.includes(book.id)
      }).map(book => book.id)
      const spot = [0, 0], derivatives = [0, 0]
      for (const [index, quantity, notional] of sources) {
        const totals = listings[index].market === 'spot' ? spot : derivatives
        totals[0] += quantity
        totals[1] += notional
      }
      const byExchange = new Map<string, [number, number]>()
      for (const [index, qty, value] of sources) {
        const exchange = listings[index].exchange
        const [base, usd] = byExchange.get(exchange) ?? [0, 0]
        byExchange.set(exchange, [base + qty, usd + value])
      }
      const cluster = clusters ? locateCluster(frame, cell, width, unit, threshold) : undefined
      const clusterSources = new Map<number, [number, number]>()
      if (cluster) {
        for (const row of frame.cells) {
          const center = (row[1] + .5) * width
          if (row[0] !== side || center < cluster.low || center > cluster.high) continue
          for (const [index, quantity, notional] of row[4] ?? []) {
            const [size, value] = clusterSources.get(index) ?? [0, 0]
            clusterSources.set(index, [size + quantity, value + notional])
          }
        }
      }
      return <div key={`${side}:${bucket}`} className="rounded border border-edge p-2 text-xs">
        <h3 className="font-semibold">{side === 0 ? 'Bid' : 'Ask'} · {fmt(low)} to {fmt(high)} · {fmt(base)} {listings[0]?.base} / ${fmt(usd)}</h3>
        <p>{Array.from(byExchange, ([exchange, [quantity, notional]]) =>
          `${venue(exchange)} ${fmt(quantity)} / $${fmt(notional)}`).join(' · ')}</p>
        <p>Spot {fmt(spot[0])} / ${fmt(spot[1])} · Derivatives {fmt(derivatives[0])} / ${fmt(derivatives[1])}</p>
        <p className="text-muted">Entire bucket covered · {full?.join(', ') || 'None'}</p>
        {!!edge?.length && <p className="text-muted">Part of bucket covered · {edge.join(', ')}</p>}
        {cluster && <details open={exact || undefined}>
          <summary className="cursor-pointer">Cluster {fmt(cluster.low - width / 2)} to {fmt(cluster.high + width / 2)} · {fmt(cluster.total)} {unit === 3 ? 'USD' : listings[0]?.base}</summary>
          <ul>{Array.from(clusterSources, ([index, [quantity, notional]]) => <li key={index}>
            {listingName(listings[index])} · {fmt(quantity)} {listings[index].base} / ${fmt(notional)}
          </li>)}</ul>
        </details>}
        <details open={exact || undefined}><summary className="cursor-pointer">Listing contributions</summary>
          <ul>{sources.map(([index, quantity, notional]) => <li key={index}>
            {listingName(listings[index])} · {fmt(quantity)} {listings[index].base} / ${fmt(notional)}
          </li>)}</ul>
        </details>
      </div>
    })}
  </div>
}

export default function AggregateCryptoDepth() {
  const [asset, setAsset] = useState('BTC')
  const [market, setMarket] = useState('')
  const [exchanges, setExchanges] = useState<string[]>(DEFAULT_VENUES)
  const [quotes, setQuotes] = useState<string[]>([])
  const [instruments, setInstruments] = useState<string[]>([])
  const [mode, setMode] = useState('absolute')
  const [unit, setUnit] = useState<2 | 3>(3)
  const [bucket, setBucket] = useState(PRICE_BUCKET.BTC!)
  const [freshness, setFreshness] = useState(DEFAULT_FRESHNESS)
  const [basis, setBasis] = useState('proportional')
  const [reference, setReference] = useState('')
  const [clusters, setClusters] = useState(false)
  const [period, setPeriod] = useState('live')
  const [legacy, setLegacy] = useState(false)
  const [recorded, setRecorded] = useState(false)
  const [end, setEnd] = useState('')
  const [recent, setRecent] = useState(() => Date.now())
  const catalog = useApi(signal => getCrypto<{ listings: Listing[]; assets: string[] }>(
    page(new URLSearchParams({ asset }).toString(), 'catalog'), signal), [asset])
  const items = catalog.data?.listings ?? []
  const venueOptions = Array.from(new Set(items.map(item => item.exchange)))
  const quoteOptions = Array.from(new Set(items.map(item => item.quote))).sort()
  const matching = items.filter(item => (!market || item.market === market) &&
    (!exchanges.length || exchanges.includes(item.exchange)) && (!quotes.length || quotes.includes(item.quote)))
  const choices = matching.sort((a, b) => Number(b.regular) - Number(a.regular) || listingName(a).localeCompare(listingName(b)))
  const request = new URLSearchParams({ asset, mode, adjustment: basis, freshness, bucket,
    ...(reference ? { reference } : {}), ...(period !== 'live' && legacy ? { legacy: '1' } : {}),
  })
  if (market) request.set('market', market)
  for (const [key, values] of [['exchange', exchanges], ['quote', quotes], ['instrument', instruments]] as const) {
    for (const value of values) request.append(key, value)
  }
  const width = Number(bucket)
  const hasSelection = instruments.length || matching.some(item => item.regular)
  const chartProps = { request: request.toString(), unit, width, relative: mode === 'relative', clusters }
  const duration = Number(period) * day
  const until = end ? Date.parse(`${end}Z`) : recent
  const valid = hasSelection && instruments.length <= 24 && width >= 1e-8 && width <= 1e6 &&
    Number(freshness) >= 1000 && Number(freshness) <= 30000
  return <section className="space-y-3 rounded-xl border border-edge bg-panel p-4" aria-label="Cross-exchange Market Depth">
    <p className="text-sm text-muted">Displayed liquidity is observational. Orders may reflect overlapping economic intent and different settlement terms. Execution size and participant identity cannot be inferred.</p>
    <div className="flex flex-wrap items-end gap-3 text-xs [&_label]:flex [&_label]:flex-col [&_label]:gap-1 [&_label]:min-w-0 [&_label]:max-w-full">
      <label>Asset <select className={control} value={asset} onChange={event => {
        const next = event.target.value
        setAsset(next)
        setMode(PRICE_BUCKET[next] ? 'absolute' : 'relative')
        setBucket(PRICE_BUCKET[next] ?? RELATIVE_BUCKET)
        setInstruments([])
        setExchanges(DEFAULT_VENUES)
        setQuotes([])
        setReference('')
      }}>
        {(catalog.data?.assets ?? [asset]).map(option => <option key={option}>{option}</option>)}
      </select></label>
      <label>Instrument type <select className={control} value={market} onChange={event => {
        setMarket(event.target.value)
        setInstruments([])
      }}>
        <option value="">Spot and derivatives</option>
        {Object.entries(MARKETS).map(([key, label]) => <option key={key} value={key}>{label}</option>)}
      </select></label>
      <label>Exchanges <select multiple size={3} className={control} value={exchanges.length ? exchanges : ['']}
        onChange={event => {
          setExchanges(listOptions(event))
          setInstruments([])
        }}>
        <option value="">All exchanges</option>
        {venueOptions.map(value => <option key={value} value={value}>{venue(value)}</option>)}
      </select></label>
      <label>Quote currencies <select multiple size={3} className={control} value={quotes.length ? quotes : ['']}
        onChange={event => {
          setQuotes(listOptions(event))
          setInstruments([])
        }}>
        <option value="">All quotes</option>
        {quoteOptions.map(value => <option key={value}>{value}</option>)}
      </select></label>
      <label>Listings <select multiple size={3} className={`${control} max-w-full`} value={instruments.length ? instruments : ['']}
        onChange={event => setInstruments(listOptions(event))}>
        <option value="">Configured books</option>
        {choices.map(item => <option key={item.id} value={item.id}>
          {listingName(item)} · {item.quote}{item.regular ? '' : item.active ? ' · not configured live' : ' · unlisted'}
        </option>)}
      </select></label>
    </div>
    <div className="flex flex-wrap items-end gap-3 text-xs [&_label]:flex [&_label]:flex-col [&_label]:gap-1 [&_label]:min-w-0 [&_label]:max-w-full">
      <label>Observation window <select className={control} value={period} onChange={event => {
        setPeriod(event.target.value)
        setRecent(Date.now())
        setRecorded(false)
      }}>
        <option value="live">Live</option><option value={15 / 1440}>15 minutes</option><option value={1 / 24}>1 hour</option><option value={1 / 4}>6 hours</option>
        <option value="1">1 day</option><option value="7">7 days</option><option value="14">14 days</option><option value="28">28 days</option>
      </select></label>
      {period !== 'live' && <label>Through (UTC) <input className={control} type="datetime-local" value={end}
        onChange={event => {
          setEnd(event.target.value)
          setRecent(Date.now())
        }} /></label>}
      <label>Price mode <select className={control} value={mode} onChange={event => {
        setMode(event.target.value)
        setBucket(event.target.value === 'relative' ? RELATIVE_BUCKET : PRICE_BUCKET[asset] ?? '25')
      }}>
        <option value="absolute">Absolute USD price</option><option value="relative">Relative distance</option><option value="basis">Basis-adjusted USD</option>
      </select></label>
      <label>Bucket width ({mode === 'relative' ? 'bps' : 'USD'}) <input className={`${control} w-24`} type="number" min={.00000001} max={1000000}
        step="any" value={bucket} onChange={event => setBucket(event.target.value)} /></label>
      <label>Quantity <select className={control} value={unit} onChange={event => setUnit(event.target.value === '2' ? 2 : 3)}>
        <option value={2}>Base ({asset})</option><option value={3}>USD equivalent</option>
      </select></label>
      <label>Max receipt age (ms) <input className={`${control} w-28`} type="number" min={1000} max={30000} step={1000}
        value={freshness} onChange={event => setFreshness(event.target.value)} /></label>
      <label>Display <select className={control} value={clusters ? 'clusters' : 'buckets'} onChange={event => setClusters(event.target.value === 'clusters')}>
        <option value="buckets">Raw buckets</option><option value="clusters">Liquidity clusters</option>
      </select></label>
      <label>Reference <select className={`${control} max-w-full`} value={reference} onChange={event => setReference(event.target.value)}>
        <option value="">Median eligible spot midpoint</option>
        {items.map(item => <option key={item.id} value={item.id}>{listingName(item)}</option>)}
      </select></label>
      {mode === 'basis' && <label>Basis adjustment <select className={control} value={basis} onChange={event => setBasis(event.target.value)}>
        <option value="proportional">Proportional</option><option value="additive">Additive</option>
      </select></label>}
    </div>
    {mode === 'basis' && <p className="text-xs text-muted">Basis-adjusted prices are synthetic. {basis === 'additive'
      ? 'USD level price + reference midpoint − listing USD midpoint.'
      : 'USD level price × reference midpoint ÷ listing USD midpoint.'} Notional uses the original USD level price.</p>}
    {period !== 'live' && <div className="flex flex-wrap gap-4 text-xs">
      <label><input type="checkbox" checked={legacy} onChange={event => setLegacy(event.target.checked)} /> Include legacy receipt-only samples</label>
      {duration <= 900001 && <label><input type="checkbox" checked={recorded} onChange={event => setRecorded(event.target.checked)} /> Replay incremental pilot books</label>}
      <p className="text-muted">Each column evaluates one cutoff. Legacy samples have unverified continuity between receipts.</p>
    </div>}
    {catalog.error && <ErrorState message={catalog.error} />}
    {catalog.loading && <LoadingState compact label="Loading crypto instruments" />}
    {!catalog.loading && !valid && <p className="text-sm text-muted">Choose up to 24 listings and valid bucket and freshness settings.</p>}
    {!catalog.loading && valid && (period === 'live'
      ? <LiveTimeline key={chartProps.request} {...chartProps} />
      : Number.isFinite(until) && until <= Date.now() ? <HistoryTimeline
        key={`${chartProps.request}:${duration}:${until}:${recorded}`} {...chartProps} end={until} duration={duration} recorded={recorded} /> :
        <p className="text-sm text-muted">Choose a historical UTC cutoff.</p>)}
  </section>
}
