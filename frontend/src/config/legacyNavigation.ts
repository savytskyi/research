import { energySections, sectionSlug } from '../lib/energy.ts'
import { optionsFlowSections } from '../lib/optionsFlow.ts'
import { marketIntelligenceSections } from '../lib/marketIntelligence.ts'

// The classic header: one row of report tabs and a second row of sections for the active tab. Kept unchanged while
// the subject-led navigation (config/navigation.ts) is reviewed; tests/navigation.test.ts checks that every link here
// is also reachable from the new navigation.

export type ReportTab = { label: string; to: string; group: string | null; section?: string }

export const reportTabs: ReportTab[] = [
  { label: 'Market Pulse', to: '/', group: null },
  { label: 'What Changed', to: '/what-changed', group: null },
  { label: 'Oil Market Overview', to: '/oil-market', group: null },
  { label: 'Inventory Intelligence', to: '/inventories', group: null },
  { label: 'Supply & Demand', to: '/supply-demand', group: null },
  { label: 'Positioning & Risk', to: '/risk', group: null },
  { label: 'Market Structure', to: '/market-structure', group: null },
  { label: 'Signal Monitor', to: '/signals', group: null },
  { label: 'Signal Research', to: '/signals/research', group: null },
  { label: 'Energy', to: '/energy', group: null, section: 'energy' },
  { label: 'Physical Flows & Disruptions', to: '/physical', group: null },
  { label: 'Hormuz & Gulf Oil Flows', to: '/gulf-flows', group: null },
  { label: 'Experimental AIS', to: '/tanker-activity', group: null },
  { label: 'Events & Catalysts', to: '/catalysts', group: null },
  { label: 'Events', to: '/events', group: null },
  { label: 'Event Studies', to: '/event-studies', group: null },
  { label: 'EIA', to: '/eia/crude-stocks', group: 'eia' },
  { label: 'OPEC / Targets', to: '/opec', group: null },
  { label: 'China Trade', to: '/china-trade', group: null },
  { label: 'China Products', to: '/china-products', group: null },
  { label: 'COT', to: '/cot', group: 'cot' },
  { label: 'JODI', to: '/jodi/production', group: 'jodi' },
  { label: 'Rig Count', to: '/rigs/oil', group: 'rigs' },
  { label: 'Markets', to: '/markets/wti', group: 'fred' },
  { label: 'Pricing / Spreads', to: '/pricing', group: null },
  { label: 'Seasonality', to: '/seasonality', group: null },
  { label: 'Charts', to: '/charts', group: null },
  { label: 'Options Flow', to: '/options-flow/overview', group: null, section: 'options' },
  { label: 'Model / Features', to: '/model/zscores', group: 'model' },
  { label: 'Data Sources', to: '/data-sources', group: null },
  { label: 'Data Recovery', to: '/data-recovery', group: null },
  { label: 'Market Intelligence', to: '/market-intelligence/drivers', group: null, section: 'market-intelligence' }
]

export const subnav: Record<string, Array<{ label: string; to: string }>> = {
  energy: energySections.map(label => ({ label, to: label === 'Overview' ? '/energy' : `/energy/${sectionSlug(label)}` })),
  options: optionsFlowSections.map(({ label, slug }) => ({ label, to: `/options-flow/${slug}` })),
  eia: [
    { label: 'Global Oil Balance & Forecasts', to: '/eia/global-balance' },
    { label: 'Overview', to: '/eia/overview' }, { label: 'Crude Stocks', to: '/eia/crude-stocks' },
    { label: 'Supply / Demand', to: '/eia/supply-demand' }, { label: 'Cushing', to: '/eia/cushing' },
    { label: 'Production', to: '/eia/production' }, { label: 'Imports / Exports', to: '/eia/imports' },
    { label: 'Refineries', to: '/eia/refinery-inputs' }, { label: 'Gasoline', to: '/eia/gasoline' },
    { label: 'Distillates', to: '/eia/distillates' }, { label: 'Jet Fuel', to: '/eia/jet-fuel' },
    { label: 'SPR', to: '/eia/spr' }, { label: 'PADD 2 / PADD 3', to: '/eia/padd2' }, { label: 'Natural Gas Storage', to: '/eia/gas-storage' }
  ],
  cot: [
    { label: 'Overview', to: '/cot' },
    { label: 'Positioning', to: '/cot/wti/positioning' }, { label: 'Managed Money', to: '/cot/wti/managed-money' },
    { label: 'Producers', to: '/cot/wti/producers' }, { label: 'Swap Dealers', to: '/cot/wti/swap-dealers' },
    { label: 'Long vs Short', to: '/cot/wti/long-vs-short' }, { label: 'Extremes', to: '/cot/wti/extremes' },
    { label: 'Open Interest', to: '/cot/wti/open-interest' }
  ],
  jodi: [
    { label: 'Global Overview', to: '/jodi/overview' }, { label: 'Production', to: '/jodi/production' },
    { label: 'Demand', to: '/jodi/demand' }, { label: 'Exports', to: '/jodi/exports' },
    { label: 'Imports', to: '/jodi/imports' }, { label: 'Product Trade', to: '/jodi/product-trade' },
    { label: 'Inventories', to: '/jodi/inventories' },
    { label: 'Refinery Intake', to: '/jodi/refinery-intake' }, { label: 'Country Explorer', to: '/jodi/country/US' },
    { label: 'Balance', to: '/jodi/balance' }
  ],
  rigs: [
    { label: 'Oil', to: '/rigs/oil' }, { label: 'Gas', to: '/rigs/gas' }, { label: 'Total', to: '/rigs/total' }
  ],
  markets: [
    { label: 'WTI', to: '/markets/wti' }, { label: 'Brent', to: '/markets/brent' },
    { label: 'Brent–WTI Spread', to: '/markets/spread' }, { label: 'U.S. Dollar', to: '/markets/usd' },
    { label: 'Henry Hub Gas', to: '/markets/henry-hub' }
  ],
  model: [
    { label: 'Standardized Z-Scores', to: '/model/zscores' }, { label: 'Feature Explorer', to: '/model/features' }
  ],
  'market-intelligence': marketIntelligenceSections.map(({ label, slug }) => ({ label, to: `/market-intelligence/${slug}` }))
}
