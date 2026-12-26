import { fetchJson } from './http.ts'
export const ASSETS = ['BTC', 'ETH', 'HYPE'] as const
export const RANGES = { '1d': '24 hours', '7d': '7 days', '30d': '30 days', '1y': '1 year' } as const
export const EXCHANGES = { binance: 'Binance', kraken: 'Kraken', hyperliquid: 'Hyperliquid' } as const
export const SOURCES = Object.keys(EXCHANGES)

export type Asset = string
export type Range = keyof typeof RANGES
export type Exchange = keyof typeof EXCHANGES
export type Bar = [time: number, open: number, high: number, low: number, close: number, volume: number, lastMinute: number, count: number]
export type Point = [time: number, value: number]
export type Market = {
  id: string
  symbol: string
  exchange: Exchange
  market: 'spot' | 'perp'
  base: Asset
  quote: string
  volumeUnit: string
  oiUnit: string
  bars: Bar[]
  funding: Point[]
  openInterest: Point[]
  context: [time: number, mark: number | null, index: number | null] | null
}
export type MarketData = { intervalMs: number; markets: Market[]; unavailable?: Exchange[] }

export async function loadMarkets(asset: Asset, range: Range, view: 'overview' | 'prices', signal: AbortSignal): Promise<MarketData> {
  return getCrypto(`markets?${new URLSearchParams({ asset, range, view })}`, AbortSignal.any([signal, AbortSignal.timeout(35_000)]))
}

export const title = (market: Market) => `${EXCHANGES[market.exchange]} ${market.market === 'spot' ? 'spot' : 'perp'} · ${market.quote}`

/** Quotient of aligned traded closes in basis points. A missing minute never borrows a price. */
export function closeSpread(numerator: Bar[], denominator: Bar[]): Point[] {
  const prices = new Map(denominator.map(bar => [bar[6], bar[4]]))
  return numerator.flatMap(bar => {
    const price = prices.get(bar[6])
    return price != null && price > 0 ? [[bar[6], 10_000 * (bar[4] / price - 1)]] : []
  })
}

export function asOhlcv(market: Market, intervalMs: number) {
  return {
    kind: 'ohlcv' as const,
    meta: {
      id: `crypto:${market.id}`, title: title(market), source: EXCHANGES[market.exchange],
      unit: market.quote, frequency: intervalMs >= 86_400_000 ? 'daily' as const : 'intraday' as const,
      timeBasis: 'instant' as const, timezone: 'UTC',
    },
    time: market.bars.map(bar => bar[0]),
    open: market.bars.map(bar => bar[1]),
    high: market.bars.map(bar => bar[2]),
    low: market.bars.map(bar => bar[3]),
    close: market.bars.map(bar => bar[4]),
    volume: market.bars.map(bar => bar[5]),
  }
}

export type Ticker = {
  price?: number | null
  return24h?: number | null
  volume24h?: number | null
  funding?: number | null
  openInterest?: number | null
}
export type LiveTick = Ticker & {
  priceAt?: number
  tickerAt?: number
  quoteAt?: number
  bid?: number | null
  ask?: number | null
  bars?: Bar[]
  restInterest?: number
  interestAt?: number
}
export type Listing = Omit<Market, 'bars' | 'context' | 'openInterest' | 'funding'> & {
  active: boolean
  status: string
  defaultCollect: boolean
  defaultFlow?: boolean
  usdFaceValue?: number | string | null
  specs: Record<string, string | number | null>
  ticker?: Ticker & { asOf: number }
}
export type Selection = { collect?: boolean; backfill?: boolean; trades?: boolean; book?: boolean }
export type Catalog = { ready?: boolean; enabled?: boolean; listings: Listing[]; selection: Record<string, Selection> }

export async function getCrypto<T>(path: string, signal?: AbortSignal): Promise<T> {
  return fetchJson(`/api/crypto/${path}`, { signal, failure: 'Crypto data could not be loaded.' })
}

export const instrumentQuery = (id: string) => new URLSearchParams({ instrument: id }).toString()
export const instrumentLink = (id: string) => `/crypto/instrument?${instrumentQuery(id)}`

export function ageLabel(now: number, liveAt?: number, delayedAt?: number) {
  if (liveAt && now - liveAt <= 20_000) return 'Live'
  if (delayedAt && now - delayedAt <= 300_000) return 'Delayed'
  if (liveAt || delayedAt) return 'Stale'
  return 'Unavailable'
}

export function shownTicker(listing: Listing, now: number, live?: LiveTick) {
  const rest = listing.ticker
  const livePrice = live?.price != null ? live : undefined
  const restPrice = rest?.price != null ? rest : undefined
  const useLive = livePrice != null && (!restPrice || fit(livePrice.priceAt, now, 20_000)
    || (livePrice.priceAt ?? 0) > restPrice.asOf)
  const stats = fit(live?.tickerAt, now, 60_000) ? live : undefined
  return {
    ...rest,
    price: useLive ? livePrice.price : restPrice?.price,
    markPrice: !useLive && restPrice != null && listing.exchange === 'hyperliquid',
    return24h: stats?.return24h ?? rest?.return24h ?? live?.return24h,
    volume24h: stats?.volume24h ?? rest?.volume24h,
    funding: stats?.funding ?? rest?.funding,
    openInterest: stats?.openInterest ?? rest?.openInterest,
    age: useLive ? ageLabel(now, livePrice.priceAt) : ageLabel(now, undefined, restPrice?.asOf),
  }
}

function fit(time: number | undefined, now: number, window: number) {
  return time != null && now - time <= window
}

export function withLiveBars(market: Market, intervalMs: number, minuteBars: Bar[]) {
  if (!minuteBars.length) return market
  const bars = market.bars.slice()
  for (const minute of minuteBars) {
    const [time, open, high, low, close, volume] = minute
    const bucket = Math.floor(time / intervalMs) * intervalMs
    const last = bars.at(-1)
    if (last && time <= last[6]) continue
    if (last?.[0] === bucket) {
      bars[bars.length - 1] = [bucket, last[1], Math.max(last[2], high), Math.min(last[3], low),
        close, last[5] + volume, time, last[7] + 1]
    } else {
      bars.push([bucket, open, high, low, close, volume, time, 1])
    }
  }
  return { ...market, bars }
}
