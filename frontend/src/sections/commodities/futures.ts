import { createElement, lazy } from 'react'
import { commodityFuturesProducts as products, commodityOptionsPath, type FuturesMarket } from '../../config/commodityOptions.ts'
import { page } from '../../config/navigation.ts'
import type { SectionRoute } from '../types.ts'

const CommodityOptionsPage = lazy(() => import('./CommodityOptionsPage.tsx'))
const names: Record<FuturesMarket, string> = {
  'natural-gas': 'Natural Gas', copper: 'Copper', gold: 'Gold', silver: 'Silver', corn: 'Corn', wheat: 'Wheat', soybeans: 'Soybeans'
}
const FuturesPage = lazy(() => import('./FuturesPage.tsx'))

const path = (market: FuturesMarket) => `/commodities/${market}/futures`

export function futuresEntry(market: FuturesMarket) {
  const product = products[market]
  return page('futures', `${product} futures`, path(market),
    'Historical bars for dated contracts, a continuous front series, curves and calendar spreads.',
    'IBKR historical futures trade bars.', { sources: ['ibkr_futures_history', 'ibkr_futures_intraday'] })
}

export const futuresRoutes: SectionRoute[] = (Object.keys(products) as FuturesMarket[]).map(market => ({
  path: path(market), element: createElement(FuturesPage, { product: products[market], key: market })
}))

export function optionsEntry(market: FuturesMarket) {
  return page('options', `${products[market]} options`, commodityOptionsPath(market),
    'Options chains, open interest, volume and implied volatility from stored snapshots.',
    'IBKR options market data.', { sources: ['commodity_options'] })
}

export const commodityOptionsRoutes: SectionRoute[] = (Object.keys(products) as FuturesMarket[]).map(market => ({
  path: commodityOptionsPath(market), element: createElement(CommodityOptionsPage, { name: names[market], symbol: products[market], key: market })
}))
