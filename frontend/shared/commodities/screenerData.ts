export const markets = {
  CL: { name: 'WTI crude', category: 'Energy', path: '/pricing', cot: '067651' },
  BZ: { name: 'Brent crude', category: 'Energy', path: '/pricing?series=brent_spot', cot: null },
  HO: { name: 'Heating oil / ULSD', category: 'Energy', path: '/pricing?series=nyh_diesel', cot: '022651' },
  RB: { name: 'RBOB gasoline', category: 'Energy', path: '/pricing?series=contract_rb1_rb2', cot: '111659' },
  NG: { name: 'Natural gas', category: 'Energy', path: '/commodities/natural-gas', cot: '023651' },
  HG: { name: 'Copper', category: 'Metals', path: '/commodities/copper', cot: '085692' },
  GC: { name: 'Gold', category: 'Metals', path: '/commodities/gold', cot: '088691' },
  SI: { name: 'Silver', category: 'Metals', path: '/commodities/silver', cot: '084691' },
  ZC: { name: 'Corn', category: 'Agriculture', path: '/commodities/corn', cot: '002602' },
  ZW: { name: 'Chicago SRW wheat', category: 'Agriculture', path: '/commodities/wheat', cot: '001602' },
  ZS: { name: 'Soybeans', category: 'Agriculture', path: '/commodities/soybeans', cot: '005602' },
} as const

export type Symbol = keyof typeof markets
export const symbols = Object.keys(markets) as Symbol[]
export const periods = ['1D', '1W', '1M', 'YTD', '1Y'] as const
export type Point = [date: string, value: number]
export type ReturnPoint = [date: string, value: number, previous: string]
export type CurvePoint = { month: string; close: number }
export type Curve = { date: string; points: CurvePoint[] }
export type Position = { date: string; net: number | null; oi: number | null; share: number | null; rank: number | null }
export type Quote = {
  price: number;
  date: string;
  at: string;
  contract: string;
  kind: 'historical' | 'intraday' | 'settlement' | 'live' | 'delayed' | 'frozen';
  source: string
}
export type Volatility = { value: number; at: string; method: string }
export type Development = { symbol: Symbol; topic: string; date: string; detail: string; path?: string }
export type MarketRow = {
  symbol: Symbol
  unit: string
  quote: Quote | null
  session: string | null
  volume: number | null
  returns: Record<typeof periods[number], number | null>
  fromHigh: number | null
  fromLow: number | null
  rv: number | null
  iv: Volatility | null
  curve: { spread: number | null; date: string; monthGap: number } | null
  position: Position | null
}
export type Snapshot = { rows: MarketRow[]; warnings: string[] }
export type History = {
  symbol: Symbol
  daily: ReturnPoint[]
  curve: Curve | null
  positions: Position[]
}

export const dayMs = 86_400_000
export const daysBetween = (first: string, last: string) => (Date.parse(last) - Date.parse(first)) / dayMs
export const dayBefore = (date: string, days: number) => new Date(Date.parse(date) - days * dayMs).toISOString().slice(0, 10)
export const pct = (price: number, base: number) => price > 0 && base > 0 ? 100 * (price / base - 1) : null

export function realizedVolatility(returns: number[]) {
  if (returns.length < 2) return null
  const logs = returns.map(value => Math.log1p(value / 100))
  const mean = logs.reduce((sum, value) => sum + value, 0) / logs.length
  return 100 * Math.sqrt(252 * logs.reduce((sum, value) => sum + (value - mean) ** 2, 0) / (logs.length - 1))
}

export function compounded(returns: number[]) {
  return 100 * (returns.reduce((value, change) => value * (1 + change / 100), 1) - 1)
}

export function monthDifference(first: string, last: string) {
  const index = (month: string) => Number(month.slice(0, 4)) * 12 + Number(month.slice(4).replace('-', '').slice(0, 2))
  return index(last) - index(first)
}

export type Benchmark = { symbol: Symbol; name: string; monthly: Point[] }
