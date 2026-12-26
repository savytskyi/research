import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { ErrorState, LoadingState } from '../../components/LoadingState'
import { ResearchActions } from '../../components/ResearchActions'
import {
  MarketDepthCanvas, depthReference, defaultLiquidityView, inIntervals, type inspect, inspectLiquidity, liquidityRaster, liquidityReference,
  type DepthOverlay, type DepthPointer, type DepthView, type Display, type LiquidityBook,
} from '@savytskyi/charts/market-depth'
import { decodeLiquidity } from './liquidityPayload'
import { createReadCache } from '../../../shared/lib/readCache'
import { fetchApi, readJson, withTimeout } from '../../lib/http'
import { instrumentQuery } from '../../lib/cryptoMarketData'
import { useCryptoPoll } from '../../hooks/useCryptoPoll'
import { useApi } from '../../hooks/useApi'
import { get } from './HistorySelection'
import { CryptoCoverage } from './CryptoCoverage'
import { depthTimeZones, type DepthTimeZone, type PriceOverlay } from './depthSelection'
import { useDepthPreferences, useDepthTimeZone } from './useDepthPreferences'
import {
  clampTime, day, decodeGzip, decodeQuantities, intensity, iso, liquidityRow, milliseconds, number, priceRange, transform,
  unrecordedDepth, viewportLiquidity, type Heatmap, type LiveDepth, type Profile, type Range, type WallMarker,
} from './depthViewport'

const field = 'rounded-md border border-edge bg-ink px-2 py-1 text-xs text-foreground'
const button = 'rounded-md border border-edge px-3 py-2 text-xs font-medium text-foreground hover:border-accent/50 disabled:opacity-40'
type Loaded = { data: Heatmap; values?: Float32Array; book?: LiquidityBook }
type Reference = { identity: string; ceiling: number; nativePercentiles?: number[] }
const precise = new Intl.NumberFormat(undefined, { maximumSignificantDigits: 15 })
const cache = createReadCache<Loaded>({
  ttlMs: 60_000, maxEntries: 6,
  shouldCache: ({ data }) => data.progress.ready > 0 && !data.progress.preparing && !data.trade_pending?.length && data.liquidity_status !== 'legacy',
})
const readViewport = async (url: string, signal: AbortSignal): Promise<Loaded> => {
  // The server reads one view at a time and can still be stopping the one a pan or zoom replaced.
  const patience = Date.now() + 120_000
  const request = () => fetchApi(url, { signal: withTimeout(130_000, signal) })
  let response = await request()
  while (response.status === 429 && Date.now() < patience) {
    await response.body?.cancel()
    await new Promise(resolve => setTimeout(resolve, 1000))
    signal.throwIfAborted()
    response = await request()
  }
  const data = await readJson<Heatmap>(response, 'Market Depth is unavailable', signal)
  const [values, book] = await Promise.all([
    decodeQuantities(data.quantities),
    data.liquidity && decodeGzip(data.liquidity.levels).then(buffer =>
      decodeLiquidity(data.liquidity!, data.columns, new DataView(buffer))),
  ])
  return { data, values, book }
}
const reachText = (distance: number, bps: number, unit = '') =>
  `${distance.toLocaleString(undefined, { maximumSignificantDigits: 3 })} ${unit} (${bps.toFixed(1)} bps, ${(bps / 100).toFixed(3)}%)`
const now = () => Math.ceil(Date.now() / 5000) * 5000
const liveEnd = () => Math.ceil(Date.now() / 30_000) * 30_000
const periods = [[900_000, '15 minutes'], [3_600_000, '1 hour'], [21_600_000, '6 hours'], [day, '1 day'], [2 * day, '2 days'], [7 * day, '1 week'], [30 * day, '30 days']] as const

function BookProfile({ profile, live, unit, base }: { profile?: Profile | null; live?: LiveDepth; unit?: string; base?: string }) {
  const book = live?.book
  const current = book && Date.now() - book.time_ms < 15_000
  const active = current ? {
    timestamp_ms: book.time_ms,
    bids: book.bids.map(([price, quantity]) => ({ price, quantity, base_quantity: null })),
    asks: book.asks.map(([price, quantity]) => ({ price, quantity, base_quantity: null })),
  } : profile
  if (!active) return null
  const max = Math.max(1e-12, ...[...active.bids, ...active.asks].map(level => Number(level.quantity)))
  return <section className="space-y-2" aria-label="Order book profile">
    <h3 className="text-sm font-semibold">{current ? 'Current order book' : 'Latest book in view'}</h3>
    <p className="text-xs text-muted">{iso(active.timestamp_ms)}{unit && ` · ${unit}`}</p>
    <div className="grid gap-3 sm:grid-cols-2">
      {(['bids', 'asks'] as const).map(side => <div key={side} className="min-w-0">
        <h4 className="mb-1 text-xs capitalize text-muted">{side}</h4>
        {active[side].slice(0, 10).map(level => <div key={level.price} className="relative flex justify-between gap-2 px-2 py-0.5 font-mono text-xs">
          <div aria-hidden="true" className={`absolute inset-y-0 left-0 ${side === 'bids' ? 'bg-positive/15' : 'bg-negative/15'}`}
            style={{ width: `${100 * Number(level.quantity) / max}%` }} />
          <span>{number.format(Number(level.price))}</span>
          <span>{number.format(Number(level.quantity))}{base && base !== unit && level.base_quantity != null
            && ` · ${number.format(level.base_quantity)} ${base}`}</span>
        </div>)}
      </div>)}
    </div>
  </section>
}

export type HeatmapAnnotation = {
  initialRange?: Range
  marker?: WallMarker
  overlay?: DepthOverlay
  tooltip?: (pointer: DepthPointer, formatTime: (stamp: number) => string) => ReactNode
  select?: (pointer: DepthPointer) => void
}

type HeatmapProps = {
  source: string; contract: string; from?: string; through?: string; cryptoWindow?: string; cryptoEnd?: string
  cryptoRange?: Range; incremental?: boolean; against?: string
  archiveGeneration?: string
  annotation?: HeatmapAnnotation
  /** Research instrument of this book. Adds research links for the chart and for a level that was clicked. */
  research?: string
}

export default function HistoricalHeatmap(props: HeatmapProps) {
  const { source, contract, from, through, cryptoWindow, cryptoEnd, cryptoRange, against, annotation, archiveGeneration } = props
  return <DepthChart key={JSON.stringify([source, contract, from, through, cryptoWindow, cryptoEnd, cryptoRange, against, annotation?.initialRange, archiveGeneration])} {...props} />
}

function DepthChart({ source, contract, from, through, cryptoWindow, cryptoEnd, cryptoRange, incremental, against, annotation, archiveGeneration, research }: HeatmapProps) {
  const crypto = Boolean(cryptoWindow || cryptoRange)
  const canFollow = crypto && !against
  const initialSpan = cryptoRange ? cryptoRange[1] - cryptoRange[0] : cryptoWindow === '24h' ? day : cryptoWindow === '6h' ? 21_600_000 : 3_600_000
  const [following, setFollowing] = useState(canFollow && !cryptoEnd && !cryptoRange)
  const [end, setEnd] = useState(() => cryptoRange?.[1] ?? (cryptoEnd ? Date.parse(cryptoEnd) : liveEnd()))
  const [duration, setDuration] = useState(initialSpan)
  const [preset, setPreset] = useState<Range | undefined>(annotation?.initialRange ?? cryptoRange)
  const [range, setRange] = useState<Range>()
  const [prices, setPrices] = useState<Range>()
  const [date, setDate] = useState('')
  const [showCoverage, setShowCoverage] = useState(false)
  // Combined venues keep the synchronized snapshot as their default.
  const sampledMethod = against ? 'latest' : 'average'
  const [method, setMethod] = useState(sampledMethod)
  const [recorded, setRecorded] = useState(false)
  const [tradeSeconds, setTradeSeconds] = useState(0)
  const { value: preferences, save: savePreferences, error: settingsError } = useDepthPreferences()
  const timeZone = useDepthTimeZone()
  const timestamp = useMemo(() => new Intl.DateTimeFormat('en-GB', {
    dateStyle: 'medium', timeStyle: 'long', timeZone,
  }), [timeZone])
  const overlayScope = crypto ? 'crypto' : 'futures'
  const preferredOverlay = preferences.overlays?.[overlayScope] ?? 'last'
  const [annotationPriceOverlay, setAnnotationPriceOverlay] = useState<PriceOverlay>('last')
  const [appearance, setAppearance] = useState<Omit<Display, 'overlay'>>(() => ({
    // Every column of a crypto book is populated, so large orders need more separation.
    logarithmic: true, intensity: 1, contrast: crypto ? 1.8 : 1, minimum: 0, bubbles: true,
  }))
  const overlay = annotation?.overlay ? annotationPriceOverlay : preferredOverlay
  const [liquidity, setLiquidity] = useState(() => crypto ? { ...defaultLiquidityView, percentile: 0 } : defaultLiquidityView)
  const normalization = useRef<Reference>(undefined)
  const display = useMemo(() => ({ ...appearance, overlay }), [appearance, overlay])
  const archiveDay = !crypto && from && from === through ? from : undefined
  const wantArchiveQuotes = archiveDay && (display.overlay === 'midpoint' || display.overlay === 'quotes')
  const [quoteRefresh, setQuoteRefresh] = useState(0)
  const archiveQuotes = useApi(signal => wantArchiveQuotes ? get<{
    sample_seconds: number
    status: 'current' | 'pending' | 'unavailable'
    profile?: Profile
    rows: { time: number; bid_price?: number; ask_price?: number }[]
  }>('best-quotes', { source, contract, date: archiveDay }, signal) : Promise.resolve(null),
  [source, contract, archiveDay, wantArchiveQuotes], { refreshKey: quoteRefresh })
  const quotePending = wantArchiveQuotes && archiveQuotes.data?.status === 'pending'
  useEffect(() => {
    if (!quotePending) return
    const timer = setTimeout(() => setQuoteRefresh(value => value + 1), 15_000)
    return () => clearTimeout(timer)
  }, [quotePending, quoteRefresh])
  const [hover, setHover] = useState<DepthPointer>()
  const [inspected, setInspected] = useState<ReturnType<typeof inspect>>()
  const [preview, setPreview] = useState(false)
  const [navigationKey, setNavigationKey] = useState(0)
  const [retry, setRetry] = useState(0)
  const [result, setResult] = useState<Loaded & { url: string; identity: string; retry: number; reference?: Reference }>()
  const [failure, setFailure] = useState<{ url: string; retry: number; message: string }>()
  const stage = useRef<HTMLDivElement>(null)
  const [fullscreen, setFullscreen] = useState(false)
  const [expanded, setExpanded] = useState(false)

  const requested = range ?? preset ?? (crypto ? [end - duration, end] as Range : undefined)
  const query = new URLSearchParams(crypto ? {
    instrument: contract, method, bookSource: recorded ? 'recorded' : 'sampled', tradeSeconds: String(tradeSeconds),
    ...(against ? { against } : {}),
  } : { source, contract, numeric: '1', ...(from && through ? { from, through } : {}),
    ...(archiveGeneration ? { archiveGeneration } : {}) })
  const identity = query.toString()
  if (requested) {
    query.set('start', iso(requested[0]))
    query.set('end', iso(requested[1]))
  }
  if (prices) {
    query.set('lowPrice', String(prices[0]))
    query.set('highPrice', String(prices[1]))
  }
  const action = crypto ? 'crypto-viewport' : 'heatmap'
  const url = `${import.meta.env.BASE_URL}api/market-depth/history/${action}?${query}`
  const error = failure?.url === url && failure.retry === retry ? failure.message : undefined
  const stale = result?.url !== url || result.retry !== retry
  const busy = stale && !error
  // Only project a raster from the same feed and aggregation onto the new axes.
  const data = result?.identity === identity ? result.data : undefined
  const values = data ? result?.values : undefined
  const book = data ? result?.book : undefined
  const reference = data ? result?.reference : undefined
  const ceiling = reference?.ceiling || 1
  const { contrast, logarithmic, intensity: exposure } = display
  const showNative = !crypto || liquidity.mode === 'cluster' && Boolean(book?.tickSize)
    || liquidity.quantity > 0 || liquidity.percentile > 0 || liquidity.relative > 0
  const detail = useMemo(() => {
    if (!showNative || !data?.rows || !book || !reference?.nativePercentiles) return
    const percentiles = reference.nativePercentiles
    return liquidityRaster(book, percentiles, liquidity, data.columns, data.rows,
      price => liquidityRow(data, price), quantity => intensity(quantity, (percentiles[98] || 1) / exposure, logarithmic, contrast),
      crypto ? [0, 1] : [0, 0, 1, 1])
  }, [showNative, data, book, reference, liquidity, exposure, logarithmic, contrast, crypto])
  const { data: liveView } = useCryptoPoll<LiveDepth>(`flow-live?${instrumentQuery(contract)}`, 2000, 35_000,
    { enabled: canFollow && following })
  const displayedRange: Range | undefined = data && [milliseconds(data.start_ns), milliseconds(data.end_ns)]
  const selectedPrice = prices ?? (data && priceRange(data))
  const activeRange = requested ?? displayedRange
  const maxSpan = recorded ? 900_000 : against ? day : method === 'maximum' ? 2 * day : 31 * day

  useEffect(() => {
    const abort = new AbortController()
    let timer: ReturnType<typeof setTimeout>
    const load = async () => {
      try {
        const next = await cache(url, signal => readViewport(url, signal), abort.signal)
        if (abort.signal.aborted) return
        setFailure(undefined)
        // Row height and column width change the summed quantity, so each zoom level
        // needs its own scale. Panning keeps the scale and stays comparable.
        const { price_step, tick_size, tick_stride, bin_seconds } = next.data
        const referenceIdentity = JSON.stringify([contract, recorded, method, against,
          bin_seconds, price_step ?? Number(tick_size) * Number(tick_stride)])
        let reference = normalization.current
        if (reference?.identity !== referenceIdentity) reference = undefined
        if (!reference && next.values?.some(value => value > 0)) {
          reference = { identity: referenceIdentity, ceiling: depthReference(next.values) }
        }
        if (!reference?.nativePercentiles && next.book?.columns.some(column => column.length)) {
          const nativePercentiles = liquidityReference(next.book)
          reference = { identity: referenceIdentity, ceiling: reference?.ceiling ?? nativePercentiles[98], nativePercentiles }
        }
        normalization.current = reference
        setResult({ url, ...next, retry, identity, reference })
        if (!following && (next.data.progress.preparing || next.data.liquidity_status === 'legacy')) {
          timer = setTimeout(load, next.data.progress.preparing ? crypto ? 2000 : 15_000 : 60_000)
        }
        else if (following) timer = setTimeout(() => setEnd(liveEnd()), 30_000)
      } catch (problem) {
        if (abort.signal.aborted) return
        setFailure({ url, retry, message: problem instanceof Error ? problem.message : String(problem) })
        if (following) timer = setTimeout(() => setEnd(liveEnd()), 30_000)
      }
    }
    void load()
    return () => {
      abort.abort()
      clearTimeout(timer)
    }
  }, [url, retry, following, identity, crypto, contract, recorded, method, against])

  const drawable = useMemo(() => {
    if (!data || !archiveQuotes.data) return data
    const start = milliseconds(data.start_ns)
    const end = milliseconds(data.end_ns)
    const archive = archiveQuotes.data
    return { ...data, quote_seconds: archive.sample_seconds,
      quotes: archive.rows.filter(row => row.time >= start && row.time < end).map(
        row => [(row.time - start) / 1000, row.bid_price ?? null, row.ask_price ?? null] as const),
    }
  }, [data, archiveQuotes.data])
  useEffect(() => {
    const changed = () => setFullscreen(document.fullscreenElement === stage.current)
    document.addEventListener('fullscreenchange', changed)
    return () => document.removeEventListener('fullscreenchange', changed)
  }, [])
  useEffect(() => {
    if (!expanded && !fullscreen) return
    const overflow = document.body.style.overflow
    if (expanded) document.body.style.overflow = 'hidden'
    const escape = (event: KeyboardEvent) => {
      if (event.key !== 'Escape') return
      setExpanded(false)
      if (document.fullscreenElement === stage.current) void document.exitFullscreen().catch(() => {})
    }
    window.addEventListener('keydown', escape)
    return () => {
      document.body.style.overflow = overflow
      window.removeEventListener('keydown', escape)
    }
  }, [expanded, fullscreen])

  function timeBounds(): Range {
    return crypto ? [0, now()] : data
      ? [milliseconds(data.range_start_ns), milliseconds(data.range_end_ns)] : [0, now()]
  }
  function move(next: Range) {
    if (!data) return
    setFollowing(false)
    setRange(clampTime(next, timeBounds(), maxSpan))
  }
  function zoomTime(factor: number, shift = 0) {
    if (activeRange) move(transform(activeRange, factor, .5, shift))
  }
  function zoomPrice(factor: number) {
    if (selectedPrice) setPrices(transform(selectedPrice, factor, .5))
  }
  function cancelWheel() {
    setNavigationKey(key => key + 1)
  }

  function commitView(view: DepthView) {
    if (view.time) {
      setFollowing(false)
      setRange(view.time)
    }
    if (view.prices) setPrices(view.prices)
  }

  function resetTime() {
    setRange(undefined)
    if (following) setEnd(liveEnd())
  }

  const reachOverlay = useMemo(() => crypto && data ? unrecordedDepth(data) : undefined, [crypto, data])
  const recordedDepth = data?.recorded_depth
  const annotationDetail = hover && annotation?.tooltip?.(hover, stamp => timestamp.format(stamp))
  // Trade preparation can lag the books. Prefer a complete, labeled midprice to scattered trades.
  const selectedOverlay = crypto && overlay === 'last' && data?.quotes?.length
    && (data.last ?? []).filter(Boolean).length < data.quotes.length / 2 ? 'midpoint' : overlay
  const evidence = inspected && (inspected.gap ??
    (inIntervals(inspected.stamp, data?.book_coverage?.unchanged) ? 'Verified unchanged book'
      : inIntervals(inspected.stamp, data?.book_coverage?.verified) ? 'Verified reconstructed book'
        : inspected.covered && data?.book_coverage ? 'Sampled depth' : undefined))
  const inspectedReach = data?.column_reach?.find(([column]) => column === inspected?.column)
  const outsideReach = inspectedReach && inspected?.price != null
    && (inspected.price < inspectedReach[1] || inspected.price > inspectedReach[2])
  const exact = data && book && inspected?.covered && inspected.cursorPrice != null && inspected.row >= 0
    ? inspectLiquidity(book, inspected.column, inspected.cursorPrice, inspected.row,
      price => liquidityRow(data, price), detail?.clusters)
    : undefined
  const [level, setLevel] = useState<Record<'side' | 'price' | 'quantity' | 'time', string>>()
  const pickLevel = () => {
    const found = exact?.[0]
    if (found && inspected) setLevel({
      side: found.channel % 2 ? 'ask' : 'bid', price: String(found.level.price), quantity: String(found.level.quantity), time: iso(inspected.stamp),
    })
  }
  const changeDisplay = <K extends keyof typeof appearance>(key: K, value: Display[K]) => setAppearance(current => ({ ...current, [key]: value }))
  const unit = data?.quantity_unit
  return <section aria-label="Market Depth" className="min-w-0 space-y-2 rounded-xl border border-edge bg-panel p-2 sm:p-3">
    <div className="flex flex-wrap items-center justify-between gap-2">
      <h2 className="text-sm font-semibold text-foreground">{contract.split(':').at(-1)} · Market Depth</h2>
      <div className="flex flex-wrap gap-2" aria-label="Market Depth navigation">
        <button type="button" className={button} disabled={!data} onClick={() => zoomTime(1, -.8)}>Earlier</button>
        <button type="button" className={button} disabled={!data} onClick={() => zoomTime(.5)}>Time +</button>
        <button type="button" className={button} disabled={!data} onClick={() => zoomTime(2)}>Time −</button>
        <button type="button" className={button} disabled={!selectedPrice} onClick={() => zoomPrice(.5)}>Price +</button>
        <button type="button" className={button} disabled={!selectedPrice} onClick={() => zoomPrice(2)}>Price −</button>
        <button type="button" className={button} onClick={() => {
          cancelWheel()
          resetTime()
          setPrices(undefined)
        }}>Reset View</button>
        <button type="button" className={button} disabled={!prices} onClick={() => {
          cancelWheel()
          setPrices(undefined)
        }}>Fit prices</button>
        <button type="button" className={button} disabled={!data} onClick={() => zoomTime(1, .8)}>Later</button>
        {canFollow && <button type="button" className={button} aria-pressed={following} onClick={() => {
          cancelWheel()
          if (following) {
            setRange(activeRange)
            setFollowing(false)
          } else {
            setRange(undefined)
            setPreset(undefined)
            setEnd(liveEnd())
            if (cryptoRange) setDuration(3_600_000)
            setFollowing(true)
          }
        }}>{following ? 'Pause live' : 'Follow Latest'}</button>}
      </div>
    </div>
    {crypto && <form className="flex flex-wrap items-end gap-3 text-xs" onSubmit={event => {
      event.preventDefault()
      const stamp = Date.parse(`${date}Z`)
      if (Number.isFinite(stamp)) {
        setEnd(Math.min(now(), stamp))
        setPreset(undefined)
        setRange(undefined)
        setFollowing(false)
      }
    }}>
      <label className="grid gap-1">Window
        <select className={field} value={duration} onChange={event => {
          if (!following && activeRange) setEnd(Math.min(now(), activeRange[1]))
          setDuration(Number(event.target.value))
          setPreset(undefined)
          setRange(undefined)
        }}>
          {!periods.some(([value]) => value === duration) && duration <= maxSpan && <option value={duration}>Selected dates</option>}
          {periods.filter(([value]) => value <= maxSpan).map(([value, name]) => <option value={value} key={value}>{name}</option>)}
        </select>
      </label>
      <label className="grid gap-1">End time (UTC)<input type="datetime-local" className={field} value={date} required onChange={event => setDate(event.target.value)} /></label>
      <button className={button}>Go to time</button>
      <label className="grid gap-1">Depth source<select className={field} value={recorded ? 'recorded' : 'sampled'} onChange={event => {
        const useRecorded = event.target.value === 'recorded'
        setRecorded(useRecorded)
        setMethod(useRecorded ? 'latest' : sampledMethod)
        setPreset(undefined)
        setRange(undefined)
        setPrices(undefined)
        setDuration(useRecorded ? 900_000 : initialSpan)
      }}>
        <option value="sampled">Sampled snapshots</option>{incremental && !against && <option value="recorded">Incremental replay</option>}
      </select></label>
      <label className="grid gap-1">Liquidity aggregation<select className={field} value={method} disabled={recorded} onChange={event => {
        setMethod(event.target.value)
        if (event.target.value === 'maximum') {
          if (activeRange && activeRange[1] - activeRange[0] > 2 * day) {
            setPreset([activeRange[1] - 2 * day, activeRange[1]])
            setRange(undefined)
          }
          setDuration(Math.min(duration, 2 * day))
        }
      }}>{!against && !recorded && <option value="average">Average resting depth</option>}
        <option value="latest">Latest observation</option><option value="maximum">Peak observed</option></select></label>
      <label className="grid gap-1">Trade aggregation<select className={field} value={tradeSeconds} onChange={event => setTradeSeconds(Number(event.target.value))}>
        <option value={0}>Per chart column</option><option value={60}>1 minute minimum</option><option value={300}>5 minutes minimum</option><option value={3600}>1 hour minimum</option>
      </select></label>
    </form>}
    {crypto && !against && <>
      <button type="button" className={button} aria-expanded={showCoverage} onClick={() => setShowCoverage(!showCoverage)}>Coverage</button>
      {showCoverage && <CryptoCoverage contract={contract} end={requested?.[1] ?? end} choose={(start, end, useRecorded = false) => {
        setRecorded(useRecorded)
        setMethod(useRecorded ? 'latest' : sampledMethod)
        setFollowing(false)
        setEnd(end)
        setDuration(end - start)
        setPreset([start, end])
        setRange(undefined)
        setPrices(undefined)
      }} />}
    </>}
    <div className="flex flex-wrap items-end gap-3 text-xs">
      <label className="grid gap-1">Liquidity view
        <select className={field} value={book?.tickSize ? liquidity.mode : 'raw'} disabled={!book?.tickSize}
          onChange={event => setLiquidity({ ...liquidity, mode: event.target.value === 'cluster' ? 'cluster' : 'raw' })}>
          <option value="raw">{crypto ? 'Price bins' : 'Raw levels'}</option>
          <option value="cluster">Clusters</option>
        </select>
      </label>
      <label className="grid gap-1">Liquidity scale<select className={field} value={display.logarithmic ? 'log' : 'linear'} onChange={event => changeDisplay('logarithmic', event.target.value === 'log')}>
        <option value="log">Logarithmic</option><option value="linear">Linear</option>
      </select></label>
      <label className="grid gap-1">Intensity<input type="range" min=".25" max="4" step=".05" value={display.intensity} onChange={event => changeDisplay('intensity', Number(event.target.value))} /></label>
      <label className="grid gap-1">Contrast<input type="range" min=".35" max="3" step=".05" value={display.contrast} onChange={event => changeDisplay('contrast', Number(event.target.value))} /></label>
      <label className="grid gap-1">Price overlay<select className={field} value={overlay} onChange={event =>
        annotation?.overlay ? setAnnotationPriceOverlay(event.target.value as PriceOverlay) :
          savePreferences({ ...preferences, overlays: { ...preferences.overlays, [overlayScope]: event.target.value as PriceOverlay } })}>
        <option value="last">Last trade</option>
        <option value="midpoint" disabled={!crypto && !archiveDay}>Midprice</option>
        <option value="quotes" disabled={!crypto && !archiveDay}>Best bid / ask</option>
        <option value="none">None</option>
      </select></label>
      <details className="min-w-0 self-end open:w-full">
        <summary className={`${field} cursor-pointer`}>More chart settings</summary>
        <div className="mt-2 flex flex-wrap items-end gap-3">
          {([
            ['quantity', 'Min. resting quantity', 'any', undefined],
            ['percentile', 'Min. percentile', 1, 100],
            ['relative', 'Relative % of P98', 1, 100],
            ['smoothing', 'Vertical smoothing %', 1, 100],
          ] as const).map(([key, label, step, max]) => <label key={key} className="grid gap-1">{label}
            <input type="number" min={0} step={step} max={max} className={`${field} w-24`}
              disabled={!book || (key === 'smoothing' && (!book.tickSize || liquidity.mode !== 'cluster'))}
              value={key === 'smoothing' ? Math.round(liquidity[key] * 100) : liquidity[key]}
              onChange={event => {
                const entered = Number(event.target.value)
                if (!Number.isFinite(entered)) return
                const value = Math.max(0, Math.min(max ?? Infinity, step === 1 ? Math.round(entered) : entered))
                setLiquidity({ ...liquidity, [key]: key === 'smoothing' ? value / 100 : value })
              }} />
          </label>)}
      <label className="grid gap-1">Time zone<select className={field} value={preferences.timeZone ?? 'UTC'} onChange={event =>
        savePreferences({ ...preferences, timeZone: event.target.value as DepthTimeZone })}>
        {depthTimeZones.map(zone => <option key={zone} value={zone}>{zone === 'local' ? 'Browser local' : zone.replaceAll('_', ' ')}</option>)}
      </select></label>
      <label className="grid gap-1">Minimum displayed trade {unit && `(${unit})`}
        <input type="number" min="0" step="any" className={`${field} w-28`} value={display.minimum} onChange={event => changeDisplay('minimum', Math.max(0, Number(event.target.value)))} />
      </label>
      <label className="flex items-center gap-1 py-1"><input type="checkbox" checked={display.bubbles} onChange={event => changeDisplay('bubbles', event.target.checked)} />Executed trades</label>
        </div>
        {book && <p className="mt-1 text-muted">Percentiles use positive native-level quantities across both sides and all columns
          in the first detailed view of this selection. The scale stays fixed while panning and zooming.
          Levels below {precise.format(detail?.threshold ?? 0)} are dimmed when using native-level filters.</p>}
      </details>
    </div>
    {data?.liquidity_status === 'legacy' && <p className="text-xs text-muted">Side-aware depth is being prepared for this archive.</p>}
    {data?.liquidity_status === 'zoom' && <p className="text-xs text-muted">Zoom in for exact levels and clusters.</p>}
    {data?.liquidity_status === 'aggregation' && <p className="text-xs text-muted">Clusters are available for latest observations from a single venue.</p>}
    {book && !book.tickSize && <p className="text-xs text-muted">Clustering requires a published fixed price increment.</p>}
    {settingsError && <p role="status" className="text-xs text-muted">{settingsError}</p>}
    {error && <div><ErrorState message={error} /><button type="button" className={button} onClick={() => setRetry(retry + 1)}>Retry</button></div>}
    {busy && !data && <LoadingState compact label="Loading Market Depth" />}
    {data && <>
      <div ref={stage} className={`bg-panel fullscreen:flex fullscreen:items-stretch ${expanded ? 'fixed inset-0 z-[100]' : 'relative'}`}>
        <button type="button" className={`${button} absolute right-0 top-0 z-10`} onClick={() => {
          setHover(undefined)
          if (expanded) setExpanded(false)
          else if (fullscreen) void document.exitFullscreen().catch(() => {})
          else if (stage.current?.requestFullscreen) void stage.current.requestFullscreen().catch(() => setExpanded(true))
          else setExpanded(true)
        }}>{fullscreen || expanded ? 'Exit fullscreen' : 'Fullscreen'}</button>
        {drawable && <MarketDepthCanvas data={drawable} values={detail?.intensity ?? values} inspectValues={values}
          display={selectedOverlay === display.overlay ? display : { ...display, overlay: selectedOverlay }} timeZone={timeZone} live={liveView} marker={annotation?.marker} overlay={annotation?.overlay ?? reachOverlay} reference={ceiling}
          precolored={Boolean(detail)} opacity={annotation?.overlay ? .32 : 1} view={{ time: activeRange, prices: selectedPrice }}
          bounds={timeBounds()} maxSpan={maxSpan} navigationKey={navigationKey}
          height={fullscreen || expanded ? '100vh' : 'clamp(320px,47vw,650px)'}
          onNavigate={commitView} onPreview={setPreview} onPlotHover={setHover} onInspect={setInspected}
          onResetAxis={axis => axis === 'time' ? resetTime() : setPrices(undefined)}
          onPlotClick={annotation?.select ?? (research ? pickLevel : undefined)} />}
        {hover && (annotationDetail || !!exact?.length) && <div role="tooltip"
          className="pointer-events-none absolute z-10 ml-2 max-w-72 space-y-1 rounded border border-edge bg-ink px-2 py-1 text-xs text-foreground"
          style={{ left: `clamp(0px, ${hover.point.x * 80 + 10}%, calc(100% - min(19rem, 95%)))`,
            top: `${hover.point.y > 0.5 ? 12 : 58}%` }}>
          {annotationDetail}
          {!annotationDetail && exact?.map(({ channel, level, cluster }) => <div key={channel}>
            <p>{channel % 2 ? 'Ask' : 'Bid'}{!crypto && (channel < 2 ? ' · Verified mean' : ' · Partial mean')} · {precise.format(level.price)} × {precise.format(level.quantity)} {unit}</p>
            {cluster && <p className="text-muted">
              Cluster {precise.format(cluster.low)}–{precise.format(cluster.high)} · Total {precise.format(cluster.total)}<br />
              Peak {precise.format(cluster.peak.price)} × {precise.format(cluster.peak.quantity)} · Center {precise.format(cluster.center)}
            </p>}
          </div>)}
        </div>}
      </div>
      <p className="min-h-5 font-mono text-xs text-muted">{inspected
        ? `${timestamp.format(inspected.stamp)}${inspected.price == null ? '' : ` · ${number.format(inspected.price)} ${data.price_unit ?? ''}`} · ${viewportLiquidity(inspected, Boolean(outsideReach), unit)}${inspected.covered && evidence ? ` · ${evidence}` : ''}${inspected.trades.length
          ? ` · Executed ${inspected.trades.map(([, , side, quantity]) => `${['sell', 'buy', 'unknown'][side]} ${number.format(quantity)}`).join(' / ')} ${unit ?? ''}` : ''}`
        : 'Drag the plot to pan · Drag an axis to scale · Double-click an axis to reset'}</p>
      {research && <ResearchActions context={{ chart: 'depth', instrument: research, ...level }} />}
      <p aria-live="polite" className="text-xs text-muted">
        {(preview || busy) ? 'Preview · Updating view · ' : stale ? 'Previous viewport · ' : ''}{following ? 'Live follow' : 'Historical view'} · {data.bin_seconds} s per column · {timeZone}
        {data.progress.preparing > 0 && ` · ${data.progress.preparing} ${!crypto ? 'captures' : data.progress.preparing === 1 ? 'hour of depth' : 'hours of depth'} preparing`}
        {data.progress.unavailable > 0 && ` · ${data.progress.unavailable} unavailable`}
        {!data.progress.ready && !data.progress.preparing && !data.progress.unavailable && ' · No retained observations in this window'}
        {!data.market?.length && ' · No retained trade observations shown'}
        {!!data.trade_pending?.length && ' · Some trade blocks await preparation. Zoom to 6 hours for raw trades.'}
        {data.book_coverage?.observed_minutes != null &&
          ` · Books in ${data.book_coverage.observed_columns}/${data.columns} columns · Samples in ${data.book_coverage.observed_minutes}/${data.book_coverage.total_minutes} UTC minutes`}
        {selectedOverlay !== overlay && ' · Midprice shown while last trades are incomplete'}
        {recorded && data.book_coverage &&
          ` · ${data.book_coverage.observed_columns} observed columns · ${data.book_coverage.unchanged_columns} verified unchanged`}
        {data.aggregation === 'average' && recordedDepth && ` · Averages ${number.format(recordedDepth.samples)} retained books`}
        {against && ' · Depth requires both venues within the same UTC second'}
        {data.aggregation === 'maximum' && ' · Peak within each column · Observation duration unknown'}
        {!!data.trade_cells_omitted && ` · ${number.format(data.trade_cells_omitted)} smaller trade cells omitted`}
      </p>
      {data.undated && <p role="note" className="text-xs text-amber">
        Raw archive: snapshots before {timestamp.format(data.undated.before_ms)} were saved without their exchange time and ran up to several minutes late. Their age is unknown, and research does not use them.
      </p>}
      {recordedDepth && <p className="text-xs text-muted">
        Recorded depth reaches {reachText(recordedDepth.price[0], recordedDepth.bps[0], data.price_unit)} below and {
          reachText(recordedDepth.price[1], recordedDepth.bps[1], data.price_unit)} above midprice in a typical book.
        Shaded prices are outside the recorded depth. Liquidity there is unknown.
      </p>}
      <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-muted">
        <span><span className="text-cyan">■</span> {crypto ? 'Bids' : 'Verified depth'}</span>
        <span><span className="text-amber">■</span> {crypto ? 'Asks' : 'Partial depth'}</span>
        <span><span className="text-positive">●</span> Buy <span className="text-negative">●</span> Sell <span className="text-violet-300">●</span> Unknown</span>
        <span>{crypto ? 'Dark intervals lack usable book evidence' : 'Dark intervals show gaps or closures'}</span>
        {recorded && data.book_coverage && <>
          <span><span className="text-positive">━</span> Verified book</span>
          <span><span className="text-accent-text">━</span> Verified unchanged</span>
          <span><span className="text-negative">■</span> Recording break or stale update</span>
        </>}
      </div>
      {!stale && selectedOverlay === overlay && overlay !== 'none' && (overlay === 'last'
        ? !data.last?.some(Boolean)
        : !drawable?.quotes?.some(([, b, a]) => overlay === 'quotes' ? b != null || a != null : b != null && a != null && Number(a) >= Number(b))) &&
        <p className="text-xs text-muted">{(archiveQuotes.loading || quotePending) && wantArchiveQuotes ? 'Loading verified quote samples' :
          `${overlay === 'last' ? 'Last trades' : overlay === 'midpoint' ? 'Midprices' : 'Best bids and asks'} unavailable in this view.`}</p>}
      {!stale && !preview && <BookProfile profile={data.profile ?? (archiveQuotes.data?.profile &&
        archiveQuotes.data.profile.timestamp_ms >= milliseconds(data.start_ns) &&
        archiveQuotes.data.profile.timestamp_ms < milliseconds(data.end_ns) ? archiveQuotes.data.profile : undefined)}
        live={liveView} unit={unit} base={data.base_unit} />}
    </>}
  </section>
}
