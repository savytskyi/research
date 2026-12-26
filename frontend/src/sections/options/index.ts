import { createElement, lazy } from 'react'
import { page } from '../../config/navigation.ts'
import type { AssetSection } from '../types.ts'

const Landing = lazy(() => import('./Volatility.tsx').then(module => ({ default: module.OptionsLanding })))
const Volatility = lazy(() => import('./Volatility.tsx'))
const VolatilityInstrument = lazy(() => import('./VolatilityInstrument.tsx'))
const OptionChains = lazy(() => import('./OptionChains.tsx'))
const StrategyFinder = lazy(() => import('./StrategyFinder.tsx'))
const MarginComparison = lazy(() => import('./MarginComparison.tsx'))
const summary = 'Screen option strategies, compare broker margin, and research volatility and listed contracts.'

export const options: AssetSection = {
  id: 'options',
  label: 'Options',
  home: '/options',
  summary,
  markets: [{
    id: 'options-research',
    label: 'Options research',
    home: '/options',
    summary,
    areas: [{
      id: 'option-research',
      label: 'Options research',
      base: '/options',
      summary,
      sections: [{
        id: 'options-pages',
        label: 'Research',
        entries: [
          page('options-strategy-finder', 'Strategy Finder', '/options/strategy-finder', 'Screen and rank option strategy candidates.',
            'Strategy filters, option payoffs and broker previews.'),
          page('options-margin-comparison', 'Margin Comparison', '/options/margin-comparison', 'Compare short-option margin across brokers.',
            'Delta and expiration targeting, broker margin and return on margin.'),
          page('options-volatility', 'Volatility', '/options/volatility', 'Cross-market implied and realized volatility.',
            'Daily IV levels, rankings, coverage and term structure.', { scope: ['/options/volatility/*'], sources: ['historical_volatility'] }),
          page('options-chains', 'Option Chains', '/options/chains', 'Review quotes and Greeks by instrument and expiration.',
            'Read-only option chain snapshots from configured providers.')
        ]
      }]
    }]
  }],
  routes: [
    { path: '/options', element: createElement(Landing) },
    { path: '/options/volatility', element: createElement(Volatility) },
    { path: '/options/volatility/:instrument', element: createElement(VolatilityInstrument) },
    { path: '/options/chains', element: createElement(OptionChains) },
    { path: '/options/strategy-finder', element: createElement(StrategyFinder) },
    { path: '/options/margin-comparison', element: createElement(MarginComparison) }
  ]
}
