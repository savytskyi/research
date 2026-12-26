import { createElement, lazy } from 'react'
import { Navigate } from 'react-router-dom'
import { page } from '../../config/navigation.ts'
import type { AssetSection } from '../types.ts'

const HeatmapPage = lazy(() => import('./HeatmapPage'))
const CryptoDepth = lazy(() => import('./CryptoDepth'))
const desk = '/market-depth'
const home = `${desk}/sessions`
const viewer = `${home}/viewer`
const summary = 'Browse capture coverage and replay historical resting liquidity and executed trades.'

export const marketDepth: AssetSection = {
  id: 'market-depth',
  label: 'Market Depth',
  home: desk,
  landing: createElement(Navigate, { to: viewer, replace: true }),
  summary,
  markets: [{
    id: 'market-depth-archive',
    label: 'Historical',
    home,
    summary,
    areas: [{
      id: 'market-depth-sessions',
      label: 'Historical sessions',
      base: home,
      summary,
      sections: [{
        id: 'sessions',
        label: 'Sessions',
        entries: [
          page('session-viewer', 'Heatmap', viewer, summary, 'Historical and live resting liquidity.', { sources: ['depth_archive'] }),
        ],
      }],
    }],
  }],
  routes: [
    { path: viewer, element: createElement(HeatmapPage) },
    { path: `${home}/crypto`, element: createElement(CryptoDepth, { embedded: true }) },
  ],
}
