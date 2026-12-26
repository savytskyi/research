import { metalsEntry } from './metals.ts'
import { createElement, lazy } from 'react'
import { page, route, subject, tab } from '../../config/navigation.ts'
import type { Market, SectionRoute } from '../types.ts'
import { futuresEntry, optionsEntry } from './futures.ts'

const metals = [
  { id: 'gold', name: 'Gold', cot: '088691' },
  { id: 'silver', name: 'Silver', cot: '084691' }
] as const

const MetalsDriversPage = lazy(() => import('./MetalsDriversPage.tsx'))
const BankParticipationPage = lazy(() => import('./BankParticipationPage.tsx'))
const BenchmarkPage = lazy(() => import('./BenchmarkPage.tsx'))
const base = (metal: typeof metals[number]) => `/commodities/${metal.id}`

export const preciousMetalMarkets: Market[] = metals.map(metal => {
  const home = base(metal)
  const summary = `World Bank monthly ${metal.id} benchmark, COMEX futures history and CFTC positioning.`
  return {
    id: metal.id, label: metal.name, home, summary,
    areas: [{
      id: `commodities-${metal.id}`, label: metal.name, base: home, summary,
      sections: [{
        id: 'prices', label: 'Prices',
        entries: [
          page('benchmark', `Monthly ${metal.id} benchmark`, `${home}/price`, 'World Bank monthly benchmark averages in U.S. dollars per troy ounce.',
            'The Pink Sheet provides a long historical benchmark.', { sources: ['world_bank_pink_sheet'] }),
          futuresEntry(metal.id), optionsEntry(metal.id)
        ]
      }, {
        id: 'positioning', label: 'Positioning',
        entries: [subject('positioning', `COMEX ${metal.id} positioning`, 'CFTC Commitments of Traders reports.', [
          route('cot', 'Positions and open interest', [
            tab('Managed money', `/cot/cftc-${metal.cot}/managed-money`, { sources: ['cftc_cot', 'cftc_cot_combined'] }),
            tab('Open interest', `/cot/cftc-${metal.cot}/open-interest`, { sources: ['cftc_cot', 'cftc_cot_combined'] })
          ], { secondary: true }),
          route('bank-participation', 'Bank Participation Report', [
            tab('Bank participation', `${home}/bank-participation`, { sources: ['cftc_bank_participation'] })
          ])
        ])]
      }, {
        id: 'drivers', label: 'Macro drivers',
        entries: [page('drivers', `${metal.name} macro drivers`, `${home}/drivers`,
          'Historical comparisons, rolling correlations and the gold-to-silver ratio.',
          '', { sources: ['world_bank_pink_sheet', 'us_macro'] })]
      }, { id: 'physical', label: 'Physical market', entries: [metalsEntry(metal.id)] }]
    }]
  }
})

export const preciousMetalRoutes: SectionRoute[] = metals.flatMap(metal => [
  { path: `${base(metal)}/bank-participation`, element: createElement(BankParticipationPage, { metal: metal.id, key: metal.id }) },
  { path: `${base(metal)}/price`, element: createElement(BenchmarkPage, { metal: metal.id, key: metal.id }) },
  { path: `${base(metal)}/drivers`, element: createElement(MetalsDriversPage, { metal: metal.id, key: metal.id }) }
])
