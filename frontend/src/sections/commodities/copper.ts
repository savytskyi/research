import { metalsEntry } from './metals.ts'
import { createElement, lazy } from 'react'
import { page, route, subject, tab } from '../../config/navigation.ts'
import type { Market, SectionRoute } from '../types.ts'
import { futuresEntry, optionsEntry } from './futures.ts'

const home = '/commodities/copper'
const benchmark = `${home}/price`
const summary = 'Global copper benchmark, COMEX futures history and CFTC positioning.'

export const copperMarket: Market = {
  id: 'copper', label: 'Copper', home, summary,
  areas: [{
    id: 'commodities-copper', label: 'Copper', base: home, summary,
    sections: [{
      id: 'benchmark', label: 'Benchmark',
      entries: [page('benchmark', 'Global copper price', benchmark, 'Monthly benchmark in U.S. dollars per metric tonne.',
        'International Monetary Fund monthly benchmark.', { sources: ['imf_macro'] }), futuresEntry('copper'), optionsEntry('copper')]
    }, {
      id: 'positioning', label: 'Positioning',
      entries: [subject('positioning', 'COMEX copper positioning', 'CFTC Commitments of Traders reports for COMEX Copper No. 1.', [
        route('cot', 'Futures positioning', [
          tab('Managed money', '/cot/cftc-085692/managed-money', { sources: ['cftc_cot', 'cftc_cot_combined'] }),
          tab('Open interest', '/cot/cftc-085692/open-interest', { sources: ['cftc_cot', 'cftc_cot_combined'] })
        ], { secondary: true })
      ])]
    }, { id: 'physical', label: 'Physical market', entries: [metalsEntry('copper')] }]
  }]
}

const BenchmarkPage = lazy(() => import('./BenchmarkPage.tsx'))
export const copperRoute: SectionRoute = { path: benchmark, element: createElement(BenchmarkPage, { metal: 'copper', key: 'copper' }) }
