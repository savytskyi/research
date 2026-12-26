import { createElement, lazy } from 'react'
import { page } from '../../config/navigation.ts'
import type { SectionRoute } from '../types.ts'
import type { Metal } from './MetalsFundamentalsPage.tsx'

const MetalsFundamentalsPage = lazy(() => import('./MetalsFundamentalsPage.tsx'))
const metals = { copper: 'Copper', gold: 'Gold', silver: 'Silver' } as const
const path = (metal: Metal) => `/commodities/${metal}/fundamentals`

export const metalsEntry = (metal: Metal) => page('fundamentals', `${metals[metal]} fundamentals`, path(metal),
  'Mine production, physical flows and selected national statistics.',
  'Historical observations and revisions from official sources.',
  { sources: metal === 'gold' ? ['usgs_metals', 'comtrade_metals', 'treasury_gold'] : ['usgs_metals', 'comtrade_metals'] })

export const metalsRoutes: SectionRoute[] = (Object.keys(metals) as Metal[]).map(metal => ({
  path: path(metal), element: createElement(MetalsFundamentalsPage, { metal, key: metal })
}))
