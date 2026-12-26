export const commodityFuturesProducts = {
  'natural-gas': 'NG', copper: 'HG', gold: 'GC', silver: 'SI', corn: 'ZC', wheat: 'ZW', soybeans: 'ZS'
} as const

export type FuturesMarket = keyof typeof commodityFuturesProducts

export const commodityOptionsPath = (market: FuturesMarket) => `/commodities/${market}/options`
