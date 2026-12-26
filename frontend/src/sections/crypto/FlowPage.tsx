import { postJson } from '../../lib/http.ts'
import { CryptoError } from './CryptoError'
import { useState } from 'react'
import { Link, useSearchParams } from 'react-router-dom'
import { LoadingState } from '../../components/LoadingState'
import { PageHeader } from '../../components/PageHeader'
import { ResearchChart, type Line } from './ResearchChart'
import { EXCHANGES, instrumentQuery, type Catalog, type Exchange, type Listing } from './marketData'
import { useCryptoPoll } from './useCryptoPoll'
import { LiveBookMetrics, type BookMetrics } from '../../components/LiveBookMetrics'
import { LiveDepthDiagnostics, type LiveDepthData } from '../../components/LiveDepthDiagnostics'

type Trade = [time: number, id: string, side: 'buy' | 'sell', price: number, quantity: number, fills: number]
type LiveTrade = { time_us: number; id: string; side: Trade[2]; price: number; quantity: number; fills: number }
type Level = [price: number, quantity: number]
type Book = { time_ms: number; bids: Level[]; asks: Level[] }
type Band = [number | null, number | null, number | null, boolean, boolean]
type BookPoint = [number, number, number, Band, Band, Band]
type FlowPoint = [number, number, number, number, number, number, number]
type Flow = { series: FlowPoint[]; recent: Trade[]; large: Trade[]; count: number
  profile: [number, number, number][]; sizes: [number, number][]; volumeUnit?: string }
type Venue = { id: string; exchange: Exchange; quote: string; flow: Flow; history: BookPoint[]
  book: BookPoint | null; samples: number; microprice?: [number, number | null][] }
type Research = { start: number; end: number; step: number; markets: Venue[] }
type LiveFlow = LiveDepthData & { trades?: LiveTrade[]; book?: Book | null; book_metrics?: BookMetrics | null }

const box = 'min-w-0 overflow-auto rounded-xl border border-edge bg-panel p-4'
const control = 'rounded-md border border-edge bg-panel px-3 py-2 text-sm'
const table = 'w-full whitespace-nowrap text-left text-sm'
const width = 'px-2 py-1.5'
const number = new Intl.NumberFormat(undefined, { maximumSignificantDigits: 7 })
const fmt = (x?: number | null) => x == null ? '—' : number.format(x)
const when = (ms: number) => new Date(ms).toISOString().slice(11, 23)
const utc = (ms: number) => new Date(ms).toISOString().slice(0, 16).replace('T', ' ')
const buyColor = '#6ee7b7'
const sellColor = '#fda4af'
const cyan = '#5ddaf4'
const neutral = '#d1d5db'
const venueColor = { binance: '#f5b942', kraken: '#ad9afe', hyperliquid: '#59d5bc' }
const label = (item: Listing) => `${EXCHANGES[item.exchange]} · ${item.symbol} · ${item.market}`

function TradeTable({ title, rows, unit }: { title: string; rows: Trade[]; unit: string }) {
  return <section className={box}>
    <h2 className="mb-2 font-semibold">{title}</h2>
    {!rows.length ? <p className="text-sm text-muted">Waiting for trade observations.</p> :
      <table className={table}>
        <thead className="text-muted"><tr>
          {['Time (UTC)', 'Aggressor', 'Price', `Size (${unit})`, 'Trade ID'].map(text =>
            <th key={text} scope="col" className={width}>{text}</th>)}
        </tr></thead>
        <tbody className="font-mono">{rows.map(([t, id, side, price, qty, count]) => <tr key={id} className="border-t border-edge">
          <td className={width}>{when(t / 1000)}</td>
          <td className={`${width} ${side === 'buy' ? 'text-emerald-300' : 'text-rose-300'}`}>{side}</td>
          <td className={width}>{fmt(price)}</td><td className={width}>{fmt(qty)}</td>
          <td className={width}>{id}{count > 1 && <span className="ml-1 text-muted">({count} fills)</span>}</td>
        </tr>)}</tbody>
      </table>}
  </section>
}

function impact(levels: Level[], size: number, mid: number, direction: number) {
  if (!Number.isFinite(size) || size <= 0) return null
  let remaining = size
  let cost = 0
  for (const [price, quantity] of levels) {
    const taken = Math.min(remaining, quantity)
    cost += taken * price
    remaining -= taken
    if (remaining <= size * 1e-10) return direction * (cost / size / mid - 1) * 10_000
  }
  return null
}

function Ladder({ book, item, metrics }: { book?: Book | null; item: Listing; metrics?: BookMetrics | null }) {
  const [size, setSize] = useState('1')
  const mid = book ? (book.bids[0][0] + book.asks[0][0]) / 2 : 0
  const face = Number(item.usdFaceValue)
  const normalize = (levels: Level[]): Level[] => face ? levels.map(([p, q]) => [p, q * face / p]) : levels
  const orderUnit = face ? item.base : item.volumeUnit
  const max = book ? Math.max(...[...book.bids.slice(0, 12), ...book.asks.slice(0, 12)].map(([, q]) => q)) : 1
  const buy = book ? impact(normalize(book.asks), Number(size), mid, 1) : null
  const sell = book ? impact(normalize(book.bids), Number(size), mid, -1) : null
  const impactLabel = (bps: number | null) => bps == null ? 'Outside sampled depth' : `${fmt(bps)} bps`
  return <section className={box}>
    <h2 className="font-semibold">Live order book</h2>
    <LiveBookMetrics data={metrics} priceUnit={item.quote} sizeUnit={item.volumeUnit} />
    {!book ? <p className="mt-2 text-sm text-muted">Waiting for a fresh book snapshot.</p> : <>
      <p className="my-2 text-sm text-muted">{when(book.time_ms)} UTC · Mid {fmt(mid)} · Spread {fmt(10_000 * (book.asks[0][0] - book.bids[0][0]) / mid)} bps</p>
      <table className={table}>
        <thead className="text-muted"><tr>
          {[`Bid size (${item.volumeUnit})`, 'Bid', 'Ask', `Ask size (${item.volumeUnit})`].map(text =>
            <th key={text} scope="col" className={width}>{text}</th>)}
        </tr></thead>
        <tbody className="font-mono">{Array.from({ length: Math.min(12, Math.max(book.bids.length, book.asks.length)) }, (_, i) => {
          const bid = book.bids[i]
          const ask = book.asks[i]
          return <tr key={i}>
            <td
              className={width}
              style={{ background: bid ? `linear-gradient(270deg, #065f4655 ${100 * bid[1] / max}%, transparent 0)` : undefined }}
            >
              {fmt(bid?.[1])}
            </td>
            <td className={`${width} text-emerald-300`}>{fmt(bid?.[0])}</td>
            <td className={`${width} text-rose-300`}>{fmt(ask?.[0])}</td>
            <td
              className={width}
              style={{ background: ask ? `linear-gradient(90deg, #9f123955 ${100 * ask[1] / max}%, transparent 0)` : undefined }}
            >
              {fmt(ask?.[1])}
            </td>
          </tr>
        })}</tbody>
      </table>
      <div className="mt-3 flex flex-wrap items-center gap-3 text-sm">
        <label>Order size ({orderUnit}) <input type="number" min="0" step="any" value={size}
          className={`${control} w-24`} onChange={event => setSize(event.target.value)} /></label>
        {Number(size) > 0 && <span>Buy {impactLabel(buy)} · Sell {impactLabel(sell)}</span>}
      </div>
      <p className="mt-2 text-xs text-muted">Estimated sweep cost versus mid, before fees, using visible levels.</p>
    </>}
  </section>
}

function LivePanels({ item }: { item: Listing }) {
  const { data, failed } = useCryptoPoll<LiveFlow>(`flow-live?${instrumentQuery(item.id)}`, 2000)
  const trades = [...(data?.trades ?? [])].sort((a, b) => b.time_us - a.time_us).slice(0, 12)
  const book = data?.book && Date.now() - data.book.time_ms < 20_000 ? data.book : null
  return <>
    {failed && <CryptoError message="The live feed could not be refreshed." />}
    <div className="grid gap-4 xl:grid-cols-2">
      <TradeTable title="Live trades" unit={item.volumeUnit}
        rows={trades.map(row => [row.time_us, row.id, row.side, row.price, row.quantity, row.fills])} />
      <Ladder item={item} book={book} metrics={data?.book_metrics} />
    </div>
    <LiveDepthDiagnostics instrument={item.id} data={data} priceUnit={item.quote} sizeUnit={item.volumeUnit}
      snapshotOnly={data?.book_metrics?.ofi_kind === 'snapshot'} />
  </>
}

function Collection({ item, saved }: { item: Listing; saved?: Catalog['selection'] }) {
  const [settings, setSettings] = useState<{ trades: boolean; book: boolean }>()
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const current = settings ?? { trades: saved?.[item.id]?.trades ?? Boolean(item.defaultFlow),
    book: saved?.[item.id]?.book ?? Boolean(item.defaultFlow) }

  async function save(next: typeof current) {
    setBusy(true)
    setError('')
    try {
      await postJson('/api/crypto/flow-selection', { id: item.id, ...next }, { signal: AbortSignal.timeout(8000) })
      setSettings(next)
    } catch (problem) {
      setError(problem instanceof Error ? problem.message : 'Settings could not be saved.')
    } finally {
      setBusy(false)
    }
  }

  return <fieldset className="flex flex-wrap gap-4 text-sm" disabled={busy || !item.active}>
    <legend className="mb-1 text-xs text-muted">Terminal collection settings</legend>
    <label className="flex items-center gap-2"><input type="checkbox" checked={current.trades}
      onChange={event => void save({ ...current, trades: event.target.checked })} />Collect trades</label>
    <label className="flex items-center gap-2"><input type="checkbox" checked={current.book}
      onChange={event => void save({ ...current, book: event.target.checked })} />Collect order books</label>
    {error && <span role="alert" className="text-rose-300">{error}</span>}
  </fieldset>
}

function VolumeProfile({ rows, item, unit }: { rows: Flow['profile']; item: Listing; unit: string }) {
  const max = Math.max(0, ...rows.map(([, buy, sell]) => buy + sell))
  return <section className={box}>
    <h2 className="font-semibold">Volume by price</h2>
    <p className="mb-2 text-xs text-muted">Price bins in {item.quote} · Volume in {unit} · Green buy / pink sell</p>
    {max > 0 ? <div className="max-h-80 overflow-y-auto">
      {[...rows].reverse().map(([price, buy, sell]) => <div key={price} className="grid grid-cols-[7rem_1fr_auto] items-center gap-3 pb-1 text-xs font-mono"
        title={`Buy ${fmt(buy)} ${unit}, sell ${fmt(sell)} ${unit}`}>
        <span>{fmt(price)}</span><div className="flex h-2 rounded-sm bg-hover">
          <span className="bg-emerald-300" style={{ width: `${100 * buy / max}%` }} />
          <span className="bg-rose-300" style={{ width: `${100 * sell / max}%` }} />
        </div><span className="min-w-16 text-right">{fmt(buy + sell)}</span>
      </div>)}
    </div> : <p className="text-sm text-muted">No trade observations.</p>}
  </section>
}

function SizeDistribution({ rows, item }: { rows: Flow['sizes']; item: Listing }) {
  const max = Math.max(0, ...rows.map(([, count]) => count))
  return <section className={box}>
    <h2 className="font-semibold">Trade size distribution</h2>
    <p className="mb-2 text-xs text-muted">Prints by notional size in {item.quote}</p>
    {max ? rows.map(([magnitude, count]) => <div key={magnitude} className="grid grid-cols-[8rem_1fr_auto] items-center gap-3 pb-2 text-xs font-mono">
      <span>{fmt(10 ** magnitude)}–{fmt(10 ** (magnitude + 1))}</span>
      <div className="h-2 rounded-sm bg-hover"><div className="h-full bg-accent" style={{ width: `${100 * count / max}%` }} /></div>
      <span>{fmt(count)}</span>
    </div>) : <p className="text-sm text-muted">No trade observations.</p>}
  </section>
}

function Comparison({ markets, step, unit, distance }: { markets: Venue[]; step: number; unit: string; distance: number }) {
  const lines: Line[] = markets.filter(venue => venue.flow.volumeUnit === unit).map(venue => ({
    id: venue.id, label: venue.id, color: venueColor[venue.exchange], step, unit,
    points: venue.flow.series.map(row => [row[0], row[6]]),
  }))
  return <>
    <ResearchChart title="Cumulative delta by venue" note={`Listings with volume denominated in ${unit}.`} lines={lines} />
    <section className={box}>
      <h2 className="mb-2 font-semibold">Liquidity and order flow by venue</h2>
      <p className="mb-2 text-xs text-muted">Flow totals cover observed prints in the selected window. Liquidity uses each venue’s latest sample in that window. †
        indicates the visible book ended within the band.</p>
      <table className={table}>
        <thead className="text-muted"><tr>{['Listing', 'Trades', 'Buy volume', 'Sell volume', 'Delta', 'Flow range (UTC)',
          'Book at (UTC)', 'Spread (bps)', 'Bid liquidity', 'Ask liquidity', 'Imbalance'].map(value =>
          <th key={value} scope="col" className={width}>{value}</th>)}</tr></thead>
        <tbody>{markets.map(venue => {
          const flow = venue.flow
          const first = flow.series[0]?.[0]
          const last = flow.series.at(-1)
          const buys = flow.series.reduce((total, row) => total + row[3], 0)
          const sells = flow.series.reduce((total, row) => total + row[4], 0)
          const book = venue.book
          const band = book?.[distance === 0 ? 3 : distance === 1 ? 4 : 5]
          const cells = [flow.count || '—', last ? `${fmt(buys)} ${flow.volumeUnit}` : '—',
            last ? `${fmt(sells)} ${flow.volumeUnit}` : '—', last ? `${fmt(last[6])} ${flow.volumeUnit}` : '—',
            first != null && last ? `${utc(first)} → ${utc(last[0])}` : '—', book ? utc(book[0]) : '—', fmt(book?.[2]),
            band ? fmt(band[0]) + (band[3] ? '' : '†') : '—', band ? fmt(band[1]) + (band[4] ? '' : '†') : '—',
            band?.[2] == null ? '—' : `${fmt(100 * band[2])}%`]
          return <tr key={venue.id} className="border-t border-edge"><th scope="row" className={width}>{venue.id}</th>
            {cells.map((value, i) => <td key={i} className={`${width} font-mono`}>{value}</td>)}</tr>
        })}</tbody>
      </table>
    </section>
  </>
}

function History({ item, window, end }: { item: Listing; window: string; end: string }) {
  const [distance, setDistance] = useState(1)
  const [compare, setCompare] = useState(false)
  const query = new URLSearchParams({ instrument: item.id, window, ...(end ? { end } : {}), ...(compare ? { compare: '1' } : {}) })
  const { data, failed, error } = useCryptoPoll<Research>(`flow?${query}`, end ? 300_000 : 60_000, 95_000)
  if (!data) return error ? <CryptoError message={error} /> : <LoadingState compact label="Loading order flow history" />
  const market = data.markets[0]
  const unit = market.flow.volumeUnit ?? item.volumeUnit
  const bandIndex = distance === 0 ? 3 : distance === 1 ? 4 : 5
  const step = data.step
  const flow = (field: 1 | 2 | 3 | 4 | 5 | 6, label: string, unit: string, color: string, bar = false): Line => ({
    id: label, label, unit, color, step, kind: bar ? 'bar' : undefined,
    points: market.flow.series.map(row => [row[0], row[field]]),
  })
  const books = (label: string, unit: string, color: string, value: (row: BookPoint) => number | null): Line => ({
    id: label, label, unit, color, step: Math.max(5000, step / 6) * 1.5,
    points: market.history.flatMap(row => {
      const y = value(row)
      return y == null ? [] : [[row[0], y]]
    }),
  })
  return <div className="space-y-4">
    <div className="flex flex-wrap items-center gap-4">
      <span className="text-sm text-muted">{utc(data.start)} → {utc(data.end)} UTC</span>
      <label className="text-sm">Liquidity band <select className={control} value={distance} onChange={event => setDistance(Number(event.target.value))}>
        {[5, 10, 25].map((value, i) => <option key={value} value={i}>±{value} bps</option>)}
      </select></label>
      <label className="flex items-center gap-2 text-sm"><input type="checkbox" checked={compare}
        onChange={event => setCompare(event.target.checked)} />Compare venues</label>
    </div>
    {failed && <CryptoError message="Order flow history could not be refreshed." />}
    {compare && <Comparison markets={data.markets} step={step} unit={unit} distance={distance} />}
    <div className="grid gap-4 xl:grid-cols-2">
      <ResearchChart title="Price and cumulative delta" note="CVD starts at zero for each window and sums captured trades."
        lines={[{ ...flow(1, 'Last trade', item.quote, neutral), axis: 'right' }, flow(6, 'Cumulative delta', unit, cyan)]} />
      <ResearchChart title="Aggressor volume and delta" lines={[flow(3, 'Buy', unit, buyColor, true),
        flow(4, 'Sell', unit, sellColor, true), flow(5, 'Delta', unit, cyan)]} />
      <ResearchChart title="Trade frequency" note={`Prints per ${step / 60_000}-minute bucket`}
        lines={[flow(2, 'Prints', 'prints', cyan, true)]} />
      <ResearchChart title="Bid–ask spread" lines={[books('Spread', 'bps', cyan, row => row[2])]} />
      <ResearchChart title="Sampled microprice" lines={[{
        id: 'microprice', label: 'Microprice', color: cyan, unit: item.quote, step: Math.max(5000, step / 6) * 1.5,
        points: (market.microprice ?? []).flatMap(([time, price]) => price == null ? [] : [[time, price]]),
      }]} />
      <ResearchChart title="Available liquidity" note="Visible lower bounds where the displayed book ends inside the band."
        lines={[books('Bid depth', item.base, buyColor, row => row[bandIndex][0]),
          books('Ask depth', item.base, sellColor, row => row[bandIndex][1])]} />
      <ResearchChart title="Order book imbalance" note="(Bid depth − ask depth) / total depth, when both sides cover the band."
        lines={[books('Imbalance', '%', cyan, row => {
          const value = row[bandIndex][2]
          return value == null ? null : value * 100
        })]} />
      <VolumeProfile rows={market.flow.profile} item={item} unit={unit} />
      <SizeDistribution rows={market.flow.sizes} item={item} />
    </div>
    <TradeTable title="Largest observed trades by notional" rows={market.flow.large} unit={item.volumeUnit} />
  </div>
}

export default function FlowPage({ defaultAsset = 'BTC' }: { defaultAsset?: string }) {
  const [params, setParams] = useSearchParams()
  const selected = params.get('instrument')
  const listingQuery = new URLSearchParams({ scope: 'flow', ...(selected ? { instrument: selected } : {}) })
  const { data: catalog, error } = useCryptoPoll<Catalog>(`catalog?${listingQuery}`, 30_000)
  const [window, setWindow] = useState('1h')
  const [date, setDate] = useState('')
  const end = date ? new Date(date + 'T23:59:59.999Z').toISOString() : ''
  const item = catalog?.listings.find(entry => entry.id === selected)
    ?? catalog?.listings.find(entry => entry.base === defaultAsset && entry.defaultFlow && entry.market === 'perp')
    ?? catalog?.listings[0]
  const choices = catalog?.listings ?? []
  const heat = new URLSearchParams({ ...(item ? { instrument: item.id } : {}), window, ...(end ? { end } : {}) })
  return <div className="space-y-4">
    <PageHeader eyebrow="Crypto" title="Order flow and liquidity"
      subtitle="Research executed trades and visible order book depth across exchanges."
      actions={<div className="flex flex-wrap gap-2">
        {item && <Link className={control} to={`/crypto/instrument?${instrumentQuery(item.id)}`}>Instrument prices</Link>}
        <Link className={control} to={`/crypto/market-depth?${heat}`}>Market Depth</Link>
      </div>} />
    {!item ? error ? <CryptoError message={error} />
      : catalog?.ready ? <CryptoError message="No order flow listings are available." />
      : <LoadingState compact label="Loading crypto listings" /> : <>
      <div className="flex flex-wrap items-end gap-3">
        <label className="text-sm">Listing <select className={control} value={item.id}
          onChange={event => setParams({ instrument: event.target.value })}>
          {choices.map(entry => <option key={entry.id} value={entry.id}>{label(entry)}</option>)}
        </select></label>
        <label className="text-sm">Window <select className={control} value={window} onChange={event => setWindow(event.target.value)}>
          <option value="1h">1 hour</option><option value="6h">6 hours</option><option value="24h">24 hours</option>
        </select></label>
        <label className="text-sm">Ending day (UTC) <input type="date" className={control} value={date}
          onChange={event => setDate(event.target.value)} /></label>
        {date && <button className={control} type="button" onClick={() => setDate('')}>Return to live</button>}
        <Link className="text-sm text-accent-text hover:underline" to="/crypto">Find another listing</Link>
      </div>
      {!date && <><Collection key={item.id} item={item} saved={catalog?.selection} /><LivePanels key={item.id} item={item} /></>}
      <History key={item.id} item={item} window={window} end={end} />
    </>}
  </div>
}
