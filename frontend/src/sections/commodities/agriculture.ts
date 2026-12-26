import { createElement, lazy } from 'react'
import { page, route, subject, tab } from '../../config/navigation.ts'
import type { Market, SectionRoute } from '../types.ts'
import { futuresEntry, optionsEntry } from './futures.ts'

export const crops = [
  { id: 'corn', label: 'Corn', cot: '002602', contract: 'Corn' },
  { id: 'wheat', label: 'Wheat', cot: '001602', contract: 'Chicago SRW wheat' },
  { id: 'soybeans', label: 'Soybeans', cot: '005602', contract: 'Soybeans' }
] as const

export const agricultureMarkets: Market[] = crops.map(({ id, label, cot, contract }) => {
  const home = `/commodities/${id}`
  const summary = `CBOT ${contract.toLowerCase()} futures, forward curves, CFTC positioning and USDA supply and demand.`
  return {
    id, label, home, summary,
    areas: [{
      id: `commodities-${id}`, label, base: home, summary,
      sections: [{
        id: 'markets', label: 'Markets', entries: [futuresEntry(id), optionsEntry(id), page('benchmark', 'Monthly benchmark prices', `${home}/price`,
          'World Bank and IMF monthly benchmarks in U.S. dollars per metric tonne.',
          'World Bank Pink Sheet and optional IMF benchmarks.', { sources: ['world_bank_pink_sheet', 'imf_macro'] })]
      }, {
        id: 'fundamentals', label: 'Fundamentals',
        entries: [page('fundamentals', 'Crop fundamentals', `${home}/fundamentals`,
          'Supply and demand balances, revisions, crop progress and weekly export sales.',
          'USDA WASDE, FAS and NASS.', { sources: ['usda_agriculture'] })]
      }, {
        id: 'positioning', label: 'Positioning',
        entries: [subject('positioning', `${contract} positioning`, 'CFTC Commitments of Traders for Chicago Board of Trade futures.', [
          route('cot', 'Futures positioning', [
            tab('Managed money', `/cot/cftc-${cot}/managed-money`, { sources: ['cftc_cot', 'cftc_cot_combined'] }),
            tab('Open interest', `/cot/cftc-${cot}/open-interest`, { sources: ['cftc_cot', 'cftc_cot_combined'] })
          ], { secondary: true })
        ])]
      }]
    }]
  }
})

const FundamentalsPage = lazy(() => import('./FundamentalsPage.tsx'))
const BenchmarkPage = lazy(() => import('./BenchmarkPage.tsx'))
export const agricultureRoutes: SectionRoute[] = crops.flatMap(({ id, label }) => [{
  path: `/commodities/${id}/price`,
  element: createElement(BenchmarkPage, { metal: id, key: id })
}, {
  path: `/commodities/${id}/fundamentals`,
  element: createElement(FundamentalsPage, { crop: id, label, key: id })
}])
