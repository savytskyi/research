import { lazy } from 'react'
import type { PanelId } from '../config/navigation'
import { DataFreshness } from './DataFreshness'
import { PriceReadings } from './PriceReadings'

function from<K extends string, M extends Record<K, React.ComponentType>>(loader: () => Promise<M>, name: K) {
  return lazy(() => loader().then(module => ({ default: module[name] })))
}

function LatestPrices() {
  return (
    <section className="rounded-xl border border-edge bg-panel p-4">
      <h2 className="text-[11px] font-bold uppercase tracking-[0.18em] text-foreground">Latest prices</h2>
      <DataFreshness sources={['pricing']} className="mb-3" />
      <PriceReadings />
    </section>
  )
}

export const subjectPanels: Record<PanelId, React.ComponentType> = {
  'physical-confirmation': from(() => import('./pulse/PhysicalConfirmation'), 'PulsePhysicalConfirmationPanel'),
  'global-balance': from(() => import('./pulse/GlobalBalance'), 'PulseGlobalBalancePanel'),
  'international-inventories': from(() => import('./pulse/InternationalInventories'), 'PulseInternationalInventoriesPanel'),
  'wti-structure': from(() => import('./pulse/WtiStructure'), 'PulseWtiStructurePanel'),
  'us-physical-flows': from(() => import('./UsPhysicalFlows'), 'SubjectUsPhysicalFlowsPanel'),
  'weekly-price': from(() => import('./WeeklyPricePanel'), 'WeeklyPricePanel'),
  'forward-curve': from(() => import('./ForwardCurve'), 'ForwardCurvePanel'),
  'wti-xop': from(() => import('./WtiXop'), 'WtiXopPanel'),
  'us-inventory-detail': from(() => import('./UsInventoryDetail'), 'UsInventoryDetailPanel'),
  'regional-product-inventories': from(() => import('./RegionalProductInventories'), 'RegionalProductInventoriesPanel'),
  'wti-big-four': from(() => import('./WtiBigFour'), 'WtiBigFourPanel'),
  'positioning-model': from(() => import('./PositioningModel'), 'PositioningModelPanel'),
  'positioning-research': from(() => import('./PositioningResearch'), 'PositioningResearchPanel'),
  'inventory-hedger': from(() => import('./InventoryHedger'), 'InventoryHedgerPanel'),
  'oil-rigs': from(() => import('./OilRigCount'), 'OilRigCountPanel'),
  'us-production': from(() => import('./UsProduction'), 'UsProductionPanel'),
  'country-production': from(() => import('./CountryProduction'), 'CountryProductionPanel'),
  'global-trade-flows': from(() => import('./GlobalTradeFlows'), 'GlobalTradeFlowsPanel'),
  hormuz: from(() => import('./HormuzDisruption'), 'HormuzDisruptionPanel'),
  'inventory-build-draw': from(() => import('./InventoryBuildDraw'), 'InventoryBuildDraw'),
  'price-readings': LatestPrices
}
