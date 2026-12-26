import { Navigate, useParams } from 'react-router-dom'
import { PolymarketPanel } from '../components/PolymarketPanel'
import { DriversPanel } from '../components/DriversPanel'
import { ScenariosPanel } from '../components/ScenariosPanel'
import { PhysicalObservationsPanel } from '../components/PhysicalObservationsPanel'
import { marketIntelligenceSections, type MarketIntelSection } from '../lib/marketIntelligence'

// Market Intelligence feature. Subsections: Drivers, Polymarket, Scenarios, Physical Markets.

// ------------------------------------------------------------------ DriversSection
function DriversSection() {
  return <DriversPanel />
}

// ------------------------------------------------------------------ PolymarketSection
function PolymarketSection() {
  return <PolymarketPanel />
}

// ------------------------------------------------------------------ ScenariosSection
function ScenariosSection() {
  return <ScenariosPanel />
}

// ------------------------------------------------------------------ PhysicalSection
function PhysicalSection() {
  return <PhysicalObservationsPanel />
}

// ------------------------------------------------------------------ page
const SECTION_COMPONENTS: Record<MarketIntelSection, () => React.ReactNode> = {
  drivers: () => <DriversSection />,
  polymarket: () => <PolymarketSection />,
  scenarios: () => <ScenariosSection />,
  physical: () => <PhysicalSection />,
}

export function MarketIntelligencePage() {
  const { section } = useParams<{ section: MarketIntelSection }>()
  const current = marketIntelligenceSections.find((s) => s.slug === section)
  if (!current) return <Navigate to="/market-intelligence/drivers" replace />

  const render = SECTION_COMPONENTS[current.slug]
  return (
    <div className="space-y-5">
      <div>
        <h1 className="text-page font-semibold text-foreground">Market Intelligence</h1>
        <p className="mt-1 text-sm text-muted">
          Drivers, prediction market signals, and scenarios set against what the market and physical data show.
        </p>
      </div>
      {render()}
    </div>
  )
}
