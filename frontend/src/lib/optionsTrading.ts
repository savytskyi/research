import type { OptionsChainRow } from '../../shared/types/optionsAnalytics'

export const TRADING_PRODUCTS = ['CL', 'MCL', 'NG', 'GC', 'SI'] as const
export const isTradingProduct = (symbol: string) => TRADING_PRODUCTS.some(product => product === symbol)
export const QUOTE_FEED: Record<number, string> = { 1: 'Live feed', 2: 'Frozen feed', 3: 'Delayed feed', 4: 'Delayed frozen feed' }

type Quote = Pick<OptionsChainRow, 'bid' | 'ask' | 'status'>
export const finite = (value: number | null | undefined): value is number => value != null && Number.isFinite(value)

export function quoteMid({ bid, ask, status }: Quote) {
  return status !== 'failed' && finite(bid) && finite(ask) && bid >= 0 && ask > 0 && ask >= bid
    ? (bid + ask) / 2 : null
}

export function expectedRange(future: number | null | undefined, iv: number | null, days: number) {
  if (!finite(future) || future <= 0 || !finite(iv) || iv <= 0 || !Number.isFinite(days) || days <= 0) return null
  const move = future * iv * Math.sqrt(days / 365)
  return [future - move, future + move] as const
}

export type StrategyLeg = { option: OptionsChainRow; side: 1 | -1 }
type FutureLeg = { entry: number; side: 1 | -1; multiplier: number; price_magnifier?: number | null; currency?: string | null }
const GREEKS = ['delta', 'gamma', 'theta', 'vega'] as const

/** Single-expiry payoff in USD. The underlying has no assumed floor, including at zero. */
export function expirationStrategy(legs: StrategyLeg[], quantity: number, pricing: 'sides' | 'mid', future?: FutureLeg) {
  const multiplier = legs[0]?.option.multiplier
  const magnifier = legs[0]?.option.price_magnifier ?? 1
  const currency = legs[0]?.option.currency ?? "USD"
  if (!Number.isSafeInteger(quantity) || quantity <= 0 || !finite(multiplier) || multiplier <= 0
    || !finite(magnifier) || magnifier <= 0 || currency !== "USD"
    || legs.some(({ option }) => option.multiplier !== multiplier
      || (option.price_magnifier ?? 1) !== magnifier || (option.currency ?? "USD") !== currency)
    || (future && (future.multiplier !== multiplier || !finite(future.entry)
      || (future.price_magnifier ?? 1) !== magnifier || (future.currency ?? "USD") !== currency))) return null

  let premium = 0
  for (const { option, side } of legs) {
    const mid = quoteMid(option)
    if (mid == null || (pricing === 'sides' && side < 0 && option.bid === 0)) return null
    const price = pricing === 'mid' ? mid : side > 0 ? option.ask! : option.bid!
    premium -= side * price
  }

  const pointValue = multiplier / magnifier
  const size = quantity * pointValue
  const payoff = (price: number) => size * (premium + (future ? future.side * (price - future.entry) : 0)
    + legs.reduce((sum, { option, side }) => sum + side * Math.max(0,
      option.right === 'C' ? price - option.strike : option.strike - price), 0))
  const strikes = [...new Set(legs.map(({ option }) => option.strike))].sort((a, b) => a - b)
  const leftSlope = size * legs.reduce((sum, leg) => sum - (leg.option.right === 'P' ? leg.side : 0), future?.side ?? 0)
  const rightSlope = size * legs.reduce((sum, leg) => sum + (leg.option.right === 'C' ? leg.side : 0), future?.side ?? 0)
  const values = strikes.map(payoff)
  const first = strikes[0], last = strikes[strikes.length - 1]
  const breaks: number[] = []
  const zero = (value: number) => Math.abs(value) < 1e-8
  if (leftSlope && first - values[0] / leftSlope < first) breaks.push(first - values[0] / leftSlope)
  for (let i = 0; i < strikes.length; i++) {
    if (zero(values[i])) breaks.push(strikes[i])
    if (i > 0 && values[i - 1] * values[i] < 0 && !zero(values[i - 1]) && !zero(values[i])) {
      breaks.push(strikes[i - 1] + (strikes[i] - strikes[i - 1]) * -values[i - 1] / (values[i] - values[i - 1]))
    }
  }
  const lastValue = values[values.length - 1]
  if (rightSlope && last - lastValue / rightSlope > last) breaks.push(last - lastValue / rightSlope)
  const greeks = Object.fromEntries(GREEKS.map(greek => [greek, legs.every(({ option }) => finite(option[greek]))
    ? (greek === "delta" || greek === "gamma" ? quantity * multiplier : size) * legs.reduce((sum, { option, side }) => sum + side * option[greek]!, greek === 'delta' ? future?.side ?? 0 : 0)
    : null])) as Record<typeof GREEKS[number], number | null>
  return {
    payoff, strikes, breaks, greeks, pointValue, premium: premium * size,
    best: leftSlope < 0 || rightSlope > 0 ? Infinity : Math.max(...values),
    worst: leftSlope > 0 || rightSlope < 0 ? -Infinity : Math.min(...values)
  }
}
