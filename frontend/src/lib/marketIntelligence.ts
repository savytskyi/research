// Market Intelligence sections. Kept apart from the page so the navigation (Layout) does not pull the feature's
// panels into the main bundle: the page itself is lazy-loaded.
export const marketIntelligenceSections = [
  { slug: 'drivers', label: 'Drivers' },
  { slug: 'polymarket', label: 'Polymarket' },
  { slug: 'scenarios', label: 'Scenarios' },
  { slug: 'physical', label: 'Physical Markets' },
] as const

export type MarketIntelSection = typeof marketIntelligenceSections[number]['slug']
