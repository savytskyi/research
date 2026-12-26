import { createElement, lazy } from 'react'
import { page } from '../../config/navigation.ts'
import type { AssetSection } from '../types.ts'
import { ASSETS, SOURCES, type Asset } from './marketData.ts'

const CryptoDepth = lazy(() => import('../market-depth/CryptoDepth.tsx'))

const CryptoPage = lazy(() => import('./CryptoPage.tsx'))
const OptionsPage = lazy(() => import('./OptionsPage.tsx'))
const optionsPath = '/crypto/options'
const FlowPage = lazy(() => import('./FlowPage.tsx'))
const BlockchainResearch = lazy(() => import('./BlockchainResearch.tsx'))
const researchPages = [
  ['network', 'On-chain analytics', 'Network activity, supply, mining and valuation.'],
  ['stablecoins', 'Stablecoin intelligence', 'Supply, peg deviations and market capitalization.'],
  ['defi', 'DeFi research', 'Chain and protocol rankings, trading, fees and yields.'],
  ['assets', 'Asset fundamentals', 'Valuation, supply and sector classifications.'],
] as const
const researchBase = '/crypto/research'
const MarketOverview = lazy(() => import('./MarketOverview.tsx'))
const DerivativesPage = lazy(() => import('./DerivativesPage.tsx'))
const InstrumentPage = lazy(() => import('./CryptoPage.tsx').then(module => ({ default: module.InstrumentPage })))
const basePath = (asset: Asset) => `/crypto/${asset.toLowerCase()}`
const views = [
  { id: 'overview', label: 'Instrument overview', description: 'Latest observations and traded candles by listing.' },
  { id: 'prices', label: 'Price comparison', description: 'Traded closes, spot–perpetual basis and cross-exchange spreads.' },
  { id: 'flow', label: 'Order flow and liquidity', description: 'Executed trades, liquidity and venue comparisons.' },
  { id: 'positioning', label: 'Market positioning', description: 'Settled funding and open-interest history by venue.' },
] as const

export const crypto: AssetSection = {
  id: 'crypto',
  label: 'Crypto',
  home: '/crypto',
  landing: createElement(MarketOverview),
  marketLabel: 'Asset',
  summary: 'Spot and perpetual markets on Binance, Kraken and Hyperliquid.',
  markets: [...ASSETS.map(asset => {
    const base = basePath(asset)
    return {
      id: asset.toLowerCase(), label: asset, home: `${base}/overview`, summary: `${asset} spot and perpetual listings.`,
      areas: [{
        id: `crypto-${asset.toLowerCase()}`, label: `${asset} markets`, base, summary: 'Prices, volume and derivatives positioning.',
        sections: [{
          id: 'crypto-analysis', label: 'Market analysis',
          entries: views.map(view => page(view.id, view.label, `${base}/${view.id}`, `${asset} · ${view.description}`, '', { sources: SOURCES })),
        }],
      }],
    }
  }), {
    id: 'crypto-options', label: 'Options', home: optionsPath,
    summary: 'BTC and ETH options research on Deribit.',
    areas: [{
      id: 'crypto-options', label: 'Options', base: optionsPath, summary: 'Chains, volatility, positioning and trades.',
      sections: [{
        id: 'crypto-options-pages', label: 'Options research',
        entries: [page('crypto-options', 'BTC and ETH options', optionsPath, 'Deribit options chains and analytics.', '',
          { sources: ['crypto_options'] })],
      }],
    }],
  }, {
    id: 'crypto-research', label: 'Research', home: `${researchBase}/network`,
    summary: 'On-chain analytics, stablecoins, DeFi and asset fundamentals.',
    areas: [{
      id: 'crypto-research', label: 'Research', base: researchBase, summary: 'Public blockchain and protocol data.',
      sections: [{
        id: 'crypto-research-pages', label: 'Blockchain research',
        entries: researchPages.map(([id, label, description]) =>
          page(id, label, `${researchBase}/${id}`, description, '', { sources: ['crypto_research'] })),
      }],
    }],
  }],
  related: [
    { label: 'Market Depth', to: '/crypto/market-depth', description: 'Browse historical and current market depth.' },
    { label: 'IBIT holdings', to: '/equities/etfs/IBIT?view=holdings', description: 'Bitcoin held by iShares Bitcoin Trust.' },
    { label: 'ETHA holdings', to: '/equities/etfs/ETHA?view=holdings', description: 'Ether held by iShares Ethereum Trust.' }
  ],
  routes: [
    { path: '/crypto/market-depth', element: createElement(CryptoDepth) },
    ...researchPages.map(([id]) => ({
      path: `${researchBase}/${id}`, element: createElement(BlockchainResearch, { key: id, section: id }),
    })),
    { path: optionsPath, element: createElement(OptionsPage) },
    { path: '/crypto/flow', element: createElement(FlowPage) },
    { path: '/crypto/derivatives', element: createElement(DerivativesPage) },
    { path: '/crypto/instrument', element: createElement(InstrumentPage) },
    ...ASSETS.flatMap(asset => views.map(view => ({
      path: `${basePath(asset)}/${view.id}`,
      element: view.id === 'positioning' ? createElement(
        DerivativesPage,
        {
          key: asset,
          defaultAsset: asset,
          defaultView: 'positioning'
        }
      )
        : view.id === 'flow' ? createElement(FlowPage, { key: asset, defaultAsset: asset })
        : createElement(CryptoPage, { key: asset, view: view.id, asset }),
    }))),
  ],
}
