import { createElement, lazy } from 'react'
import { page } from '../../config/navigation.ts'
import type { AssetSection } from '../types.ts'
import { dashboards, type Dashboard } from '../../../shared/macro/indicators.ts'

const DashboardPage = lazy(() => import('./MacroPages.tsx'))
const TreasuryCurvePage = lazy(() => import('./MacroPages.tsx').then(module => ({ default: module.TreasuryCurvePage })))
const RateDifferentialPage = lazy(() => import('./MacroPages.tsx').then(module => ({ default: module.RateDifferentialPage })))
const MonetaryPolicyPage = lazy(() => import('./MonetaryPolicyPage.tsx'))
const RevisionPage = lazy(() => import('./RevisionPage.tsx'))
const LiquidityPage = lazy(() => import('./LiquidityPage.tsx'))
const CrossAssetPage = lazy(() => import('./CrossAssetPage.tsx'))
const CyclePage = lazy(() => import('./CyclePage.tsx'))
const ReleasesPage = lazy(() => import('./ReleasePages.tsx'))
const EventStudiesPage = lazy(() => import('../../pages/EventStudiesPage.tsx').then(module => ({ default: module.EventStudiesPage })))

const ReleaseDetail = lazy(() => import('./ReleasePages.tsx').then(module => ({ default: module.ReleaseDetail })))

function dashboardEntry(id: Dashboard) {
  const { title, subtitle, sources } = dashboards[id]
  return page(id, title, `/macro/${id}`, subtitle, '', { sources })
}

const areas = [
  {
    id: 'macro-economics', label: 'Macroeconomics', base: '/macro',
    summary: 'Inflation, employment, growth and economic activity across countries and regions.',
    sections: [
      { id: 'indicators', label: 'Economic indicators', entries: [
        dashboardEntry('inflation'), dashboardEntry('employment'), dashboardEntry('growth'),
        dashboardEntry('activity'), dashboardEntry('finance-trade'),
      ] },
      { id: 'revision-research', label: 'Research', entries: [
        page(
            'cross-asset',
            'Cross-Asset Research',
            '/macro/cross-asset',
            'Historical asset returns across economic regimes and relationships with macro indicators.',
            ''
          ),
        page('liquidity', 'Liquidity and financial conditions', '/macro/liquidity', 'Central bank balance sheets, money, credit and financial stress.', '',
          { sources: ['us_macro', 'bis', 'ecb', 'world_bank'] }),
        page('cycles', 'Economic cycles', '/macro/cycles', 'Growth and inflation regimes, leading indicators and historical recessions.', '',
          { sources: ['publisher_vintages', 'eurostat'] }),
        page('revisions', 'Historical vintages and revisions', '/macro/revisions', 'Compare first and revised readings and explore historical revision distributions.', '',
          { sources: ['publisher_vintages'] }),
      ] },
      { id: 'releases', label: 'Calendar', entries: [
        page('event-studies', 'Economic release impact', '/macro/event-studies', 'Historical market reactions to economic releases and rate decisions.', '',
          { sources: ['macro_calendar', 'publisher_vintages', 'pricing'] }),
        page('releases', 'Economic calendar', '/macro/releases', 'Upcoming economic releases, central bank decisions and release history.', ''),
      ] },
    ],
  },
  {
    id: 'macro-fixed-income', label: 'Fixed income', base: '/macro/fixed-income',
    summary: 'Government yields, yield curves, policy rates and credit spreads.',
    sections: [{ id: 'rates', label: 'Rates', entries: [
      dashboardEntry('rates'),
      page('monetary-policy', 'Monetary policy', '/macro/monetary-policy', 'Policy rate cycles, upcoming decisions and futures-implied rates.', '',
        { sources: ['us_macro', 'bis', 'macro_calendar', 'ibkr_futures_history'] }),
      page(
          'treasury-curve',
          'Government yield curves',
          '/macro/treasury-curve',
          'Compare U.S. and euro area historical yield curves.',
          '',
          { sources: [
              'ecb'
            ] }
        ),
      page(
          'sovereign-spreads',
          'Sovereign yield spreads',
          '/macro/sovereign-spreads',
          'Compare monthly 10-year government bond yields.',
          '',
          { sources: ['us_macro'] }
        ),
    ] }],
  },
  {
    id: 'macro-fx', label: 'Foreign exchange', base: '/macro/fx',
    summary: 'Spot rates, trade-weighted indices, policy rate differentials and CFTC positioning.',
    sections: [{ id: 'currencies', label: 'Currencies', entries: [
      dashboardEntry('currencies'),
        dashboardEntry('positioning'),
      page(
          'rate-differential',
          'Policy rate differentials',
          '/macro/rate-differential',
          'Compare central bank policy rates across economies.',
          '',
          { sources: ['us_macro'] }
        ),
    ] }],
  },
]

export const macro: AssetSection = {
  id: 'macro',
  label: 'Macro',
  home: '/macro',
  summary: 'Economic indicators, fixed income and foreign exchange.',
  markets: [{ id: 'economies', label: 'Economies', home: '/macro', summary: 'Economic indicators and markets', areas }],
  related: [
    { label: 'TLT portfolio', to: '/equities/etfs/TLT?view=holdings', description: 'Long-dated Treasury portfolio and reported flows.' },
    { label: 'HYG portfolio', to: '/equities/etfs/HYG?view=holdings', description: 'High-yield corporate bond portfolio and reported flows.' }
  ],
  routes: [
    ...(Object.keys(dashboards) as Dashboard[]).map(id => ({
      path: `/macro/${id}`, element: createElement(DashboardPage, { key: id, dashboard: id }),
    })),
    { path: '/macro/monetary-policy', element: createElement(MonetaryPolicyPage) },
    { path: '/macro/treasury-curve', element: createElement(TreasuryCurvePage) },
    { path: '/macro/sovereign-spreads', element: createElement(RateDifferentialPage, { sovereign: true }) },
    { path: '/macro/rate-differential', element: createElement(RateDifferentialPage) },
    { path: '/macro/liquidity', element: createElement(LiquidityPage) },
    { path: '/macro/cross-asset', element: createElement(CrossAssetPage) },
    { path: '/macro/cycles', element: createElement(CyclePage) },
    { path: '/macro/revisions', element: createElement(RevisionPage) },
    { path: '/macro/releases', element: createElement(ReleasesPage) },
    { path: '/macro/releases/:event', element: createElement(ReleaseDetail) },
    { path: '/macro/event-studies', element: createElement(EventStudiesPage, { macro: true }) },
  ],
}
