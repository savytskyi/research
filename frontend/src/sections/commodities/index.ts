import { createElement, lazy } from 'react'
import { metalsRoutes } from './metals.ts'
import { navigation } from '../../config/navigation.ts'
import type { AssetSection } from '../types.ts'
import { agricultureMarkets, agricultureRoutes } from './agriculture.ts'
import { copperMarket, copperRoute } from './copper.ts'
import { naturalGasAreas, naturalGasRoutes } from './naturalGas.ts'
import { commodityOptionsRoutes, futuresRoutes } from './futures.ts'
import { preciousMetalMarkets, preciousMetalRoutes } from './preciousMetals.ts'

// Commodities: one market per commodity. Oil is the existing dashboard, unchanged: its areas are those of
// config/navigation.ts (Data Explorer and Administration there are global tools, sections/registry.ts).
// A commodity gets the pages its data supports; it does not copy Oil's structure.

const SessionViewer = lazy(() => import('../market-depth/SessionViewer.tsx'))

const MarketScreener = lazy(() => import('./MarketScreener.tsx'))

export const commodities: AssetSection = {
  id: 'commodities',
  label: 'Commodities',
  home: '/commodities',
  needsOilCatalog: true,
  landing: createElement(MarketScreener),
  marketLabel: 'Commodity',
  summary: 'Commodity markets: prices, curves, positioning, fundamentals and physical flows, as far as each commodity’s collected data reach.',
  markets: [
    {
      id: 'oil',
      label: 'Oil',
      home: '/',
      summary: 'Crude oil and refined products: prices, futures curves and options, positioning, inventories, supply and demand, trade, shipping, events and research.',
      areas: navigation.filter((area) => !area.utility)
    },
    {
      id: 'natural-gas', label: 'Natural gas', home: '/commodities/natural-gas',
      summary: naturalGasAreas[0].summary,
      areas: naturalGasAreas
    },
    copperMarket,
    ...preciousMetalMarkets,
    ...agricultureMarkets
  ],
  related: [
    { label: 'Market Depth', to: '/commodities/market-depth', description: 'Browse recorded order books and executed trades.' },
    { label: 'USO futures holdings', to: '/equities/etfs/USO?view=holdings', description: 'WTI futures held by United States Oil Fund.' },
    { label: 'UNG futures holdings', to: '/equities/etfs/UNG?view=holdings', description: 'Natural gas futures held by United States Natural Gas Fund.' },
    { label: 'BNO futures holdings', to: '/equities/etfs/BNO?view=holdings', description: 'Brent futures held by United States Brent Oil Fund.' },
    { label: 'GLD bullion holdings', to: '/equities/etfs/GLD?view=holdings', description: 'Gold held by SPDR Gold Shares.' },
    { label: 'SLV bullion holdings', to: '/equities/etfs/SLV?view=holdings', description: 'Silver held by iShares Silver Trust.' }
  ],
  routes: [{ path: '/commodities/market-depth', element: createElement(SessionViewer, { asset: 'commodities' }) }, ...naturalGasRoutes, copperRoute, ...preciousMetalRoutes, ...metalsRoutes, ...futuresRoutes, ...commodityOptionsRoutes, ...agricultureRoutes]
}
