import { createElement, lazy } from 'react'
import type { SectionRoute } from '../types.ts'
import { page, route, subject, tab, type NavArea } from '../../config/navigation.ts'
import { futuresEntry, optionsEntry } from './futures.ts'

const fundamentals = '/commodities/natural-gas/fundamentals-score'
const NaturalGasFundamentals = lazy(() => import('./NaturalGasFundamentalsPage.tsx'))
const balance = '/commodities/natural-gas/balance'
const NaturalGasBalance = lazy(() => import('./NaturalGasBalancePage.tsx'))
const storageReports = '/commodities/natural-gas/storage-reports'
const StorageReports = lazy(() => import('./NaturalGasStorageReportsPage.tsx'))
export const naturalGasRoutes: SectionRoute[] = [
  { path: fundamentals, element: createElement(NaturalGasFundamentals) },
  { path: balance, element: createElement(NaturalGasBalance) },
  { path: storageReports, element: createElement(StorageReports) }
]

export const naturalGasAreas: NavArea[] = [{
  id: 'natural-gas', label: 'Natural gas', base: '/commodities/natural-gas',
  summary: 'Henry Hub spot, US and European storage, LNG and pipeline flows, gas drilling and heating-demand weather, and NYMEX futures positioning.',
  sections: [
    {
      id: 'markets', label: 'Markets', entries: [
        page('henry-hub', 'Henry Hub spot', '/markets/henry-hub', 'Daily Henry Hub spot price: level, returns and rolling percentile.',
          'U.S. physical benchmark for natural gas.'),
        futuresEntry('natural-gas'), optionsEntry('natural-gas'),
        subject('positioning', 'NYMEX gas positioning', 'CFTC Commitments of Traders reports for NYMEX natural gas.', [
          route('cot', 'Futures positioning', [
            tab('Managed money', '/cot/cftc-023651/managed-money', { sources: ['cftc_cot', 'cftc_cot_combined'] }),
            tab('Open interest', '/cot/cftc-023651/open-interest', { sources: ['cftc_cot', 'cftc_cot_combined'] })
          ], { secondary: true })
        ])
      ]
    },
    {
      id: 'fundamentals', label: 'Fundamentals', entries: [
        page('fundamentals-score', 'Fundamentals Score', fundamentals,
          'U.S. storage tightness, physical balances, STEO outlook, futures curve and positioning scores.',
          'Independent readings with historical scores and source coverage.'),
        page('balance', 'U.S. supply & demand', balance, 'Monthly production, gas use by sector, pipeline trade and LNG exports with historical comparisons.',
          'EIA Natural Gas Monthly and international prices from the World Bank.', { sources: ['eia_gas_monthly', 'noaa_gfs', 'world_bank_pink_sheet'] }),
        subject('storage', 'Storage', 'US Lower 48 working gas against its seasonal range, and European storage, LNG send-out and pipeline flows.', [
          route('us-storage', 'US working gas storage (EIA)', [
            tab('Working gas', '/eia/gas-storage', { group: 'eia', sources: ['eia_gas_weekly'] }),
            tab('Report reactions', storageReports, { sources: ['eia_gas_weekly'] })
          ]),
          route('europe-storage', 'European storage, LNG & pipelines', [
            tab('Storage & LNG', '/energy/gas-lng'), tab('Pipeline flows', '/energy/gas-lng/pipeline-flows', { sources: ['entsog'] })
          ], { scope: ['/energy/gas-lng'], secondary: true })
        ]),
        subject('drilling-weather', 'Drilling & weather', 'Baker Hughes gas-directed rigs, and population-weighted heating and cooling degree days against weekly storage.', [
          route('gas-rigs', 'Gas rig count', [tab('Gas rigs', '/rigs/gas', { group: 'rigs' })], { secondary: true }),
          route('weather', 'Weather & degree days', [tab('Weather', '/energy/weather')], { secondary: true })
        ])
      ]
    }
  ]
}]
