import { createElement, lazy } from 'react'
import { page } from '../../config/navigation.ts'
import type { AssetSection } from '../types.ts'

const SessionViewer = lazy(() => import('../market-depth/SessionViewer.tsx'))

const Instruments = lazy(() => import('./Instruments.tsx'))
const Collection = lazy(() => import('./Collection.tsx'))
const Company = lazy(() => import('./Company.tsx'))
const Instrument = lazy(() => import('./Instrument.tsx'))
const MarketOverview = lazy(() => import('./MarketOverview.tsx'))
const Sectors = lazy(() => import('./Sectors.tsx'))
const Screener = lazy(() => import('./Screener.tsx'))
const Options = lazy(() => import('./Options.tsx'))
const Volatility = lazy(() => import('./Volatility.tsx'))
const Ownership = lazy(() => import('./Ownership.tsx'))
const Earnings = lazy(() => import('./Earnings.tsx'))
const ETFs = lazy(() => import('./ETFs.tsx'))
const Watchlists = lazy(() => import('./Watchlists.tsx'))

export const equities: AssetSection = {
  id: 'equities',
  label: 'Equities',
  home: '/equities',
  landing: createElement(MarketOverview),
  summary: 'Find listed stocks, ETFs and indices and explore historical prices and company fundamentals.',
  markets: [{
    id: 'listed-equities',
    label: 'Listed markets',
    home: '/equities/research',
    summary: 'Market prices, financial statements and company research.',
    areas: [{
      id: 'equities-research',
      label: 'Research',
      base: '/equities/research',
      summary: 'Search the instrument catalog and open an instrument to see available price series.',
      sections: [{
        id: 'equities-instruments',
        label: 'Market data',
        entries: [
          page('equities-market-depth', 'Market Depth', '/equities/market-depth', 'Browse recorded order books and executed trades.', '', { sources: ['depth_archive'] }),
          page('equities-overview', 'Market overview', '/equities', 'Major indices, stock breadth and movers.',
            'Daily returns, performance charts and heatmaps.', { sources: ['equity_market'] }),
          page('equities-sectors', 'Sectors & industries', '/equities/sectors', 'Sector ETF performance and company comparisons.',
            'Historical performance, relative strength and rotation against SPY.', { sources: ['equity_market', 'equity_company_research'] }),
          page('equities-volatility', 'Volatility', '/equities/volatility', 'Underlying implied and realized volatility.',
            'Compare volatility, its historical range and the implied-to-realized spread.', { sources: ['equity_market'] }),
          page('equities-options', 'Options', '/equities/options', 'Stock and ETF option chains and snapshots.',
            'IV surfaces, contract quotes, volume and open interest.', { sources: ['equity_options'] }),
          page('equities-screener', 'Stock screener', '/equities/screener', 'Filter stocks using prices and fundamentals.',
            'Search, sort and save screens.', { sources: ['equity_market', 'equity_company_research'] }),
          page('equities-ownership', 'Ownership & Positioning', '/equities/ownership',
            'Institutional and insider holdings, significant shareholders and short interest.',
            'SEC filings and FINRA settlement data.', { sources: ['equity_ownership'] }),
          page('equities-earnings', 'Earnings', '/equities/earnings', 'Upcoming announcements and quarterly results.',
            'Research earnings price and volatility reactions.', { sources: ['equity_company_research', 'equity_market', 'equity_options'] }),
          page('equities-etfs', 'ETFs', '/equities/etfs', 'Fund profiles, portfolios and reported flows.',
            'Research holdings, exposures and historical fund assets.', { scope: ['/equities/etfs/*'], sources: ['equity_etfs'] }),
          page('equities-watchlists', 'Watchlists', '/equities/watchlists', 'Track selected instruments.',
            'Browser-saved watchlists with closes, returns and fundamentals.', { sources: ['equity_market', 'equity_company_research'] }),
          page('equities-catalog', 'Instruments', '/equities/instruments', 'Search stocks, ETFs and indices.',
            'Instrument search and individual listing research.', { scope: ['/equities/instruments/*'], sources: ['equity_market'] }),
          page('equities-companies', 'Companies', '/equities/companies', 'Research financials and valuation.',
            'Company profiles, financial statements, earnings and corporate actions.',
            { scope: ['/equities/companies/*'], sources: ['equity_company_research', 'equity_market'] })
        ]
      }]
    }]
  }],
  routes: [
    { path: '/equities/market-depth', element: createElement(SessionViewer, { asset: 'equities' }) },
    { path: '/equities/earnings', element: createElement(Earnings) },
    { path: '/equities/etfs', element: createElement(ETFs) },
    { path: '/equities/etfs/:symbol', element: createElement(ETFs) },
    { path: '/equities/options', element: createElement(Options) },
    { path: '/equities/volatility', element: createElement(Volatility) },
    { path: '/equities/sectors', element: createElement(Sectors) },
    { path: '/equities/ownership', element: createElement(Ownership) },
    { path: '/equities/screener', element: createElement(Screener) },
    { path: '/equities/watchlists', element: createElement(Watchlists) },
    { path: '/equities/companies', element: createElement(Instruments, { research: true }) },
    { path: '/equities/companies/:id', element: createElement(Company) },
    { path: '/equities/collection', element: createElement(Collection) },
    { path: '/equities/instruments', element: createElement(Instruments) },
    { path: '/equities/instruments/:id', element: createElement(Instrument) }
  ],
  related: [
    { label: 'WTI vs oil equities (XOP)', to: '/desk/financial/macro#wti-xop', description: 'Adjusted daily XOP closes from IBKR against WTI futures.' }
  ]
}
