import { createElement, lazy } from 'react'
import type { AssetSection } from '../types.ts'

const ResearchPage = lazy(() => import('./ResearchPage'))
const home = '/ai'

export const aiResearch: AssetSection = {
  id: 'ai-research',
  label: 'AI Research',
  home,
  landing: createElement(ResearchPage),
  summary: 'Ask questions about the data collected on this installation.',
  markets: [],
  routes: [{ path: `${home}/:conversation`, element: createElement(ResearchPage) }],
}
