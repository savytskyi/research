import { pluginContributionPath } from '../shared/plugins.ts'
import { usePlugins } from './plugins/context'
import type { Catalog } from './config/navigation'
import { lazy } from 'react'
import { LoadingState } from './components/LoadingState'
import { RouteRedirect } from './components/RouteRedirect'
import { Route, Routes } from 'react-router-dom'
import { sections } from './sections/registry'

// Every route of the dashboard. App renders it for the browser URL; EmbeddedRoute renders it inside subject pages at
// an existing route's own path (in a memory router), so an embedded page behaves exactly as on its own URL.


const OilMarketPage = lazy(() => import('./pages/OilMarketPage').then(module => ({ default: module.OilMarketPage })))
const OilEvidencePage = lazy(() => import('./pages/OilMarketPage').then(module => ({ default: module.OilEvidencePage })))

const SteoPage = lazy(() => import('./pages/SteoPage').then(module => ({ default: module.SteoPage })))
const OpecPage = lazy(() => import('./pages/OpecPage').then(module => ({ default: module.OpecPage })))

const EnergyPage = lazy(() => import('./pages/EnergyPage').then(module => ({ default: module.EnergyPage })))

const PhysicalFlowsPage = lazy(() => import('./pages/PhysicalFlowsPage').then(module => ({ default: module.PhysicalFlowsPage })))
const GulfFlowsPage = lazy(() => import('./pages/GulfFlowsPage').then(module => ({ default: module.GulfFlowsPage })))
const TankerActivityPage = lazy(() => import('./pages/TankerActivityPage').then(module => ({ default: module.TankerActivityPage })))
const ChinaTradePage = lazy(() => import('./pages/ChinaTradePage').then((module) => ({ default: module.ChinaTradePage })))
const ChinaProductsPage = lazy(() => import('./pages/ChinaProductsPage').then((module) => ({ default: module.ChinaProductsPage })))
const MarketPulsePage = lazy(() => import('./pages/MarketPulsePage').then((module) => ({ default: module.MarketPulsePage })))
const InventoryIntelPage = lazy(() => import('./pages/InventoryIntelPage').then((module) => ({ default: module.InventoryIntelPage })))
const RiskPage = lazy(() => import('./pages/RiskPage').then(module => ({ default: module.RiskPage })))
const SignalMonitorPage = lazy(() => import('./pages/SignalMonitorPage').then(module => ({ default: module.SignalMonitorPage })))
const QuantLabPage = lazy(() => import('./pages/QuantLabPage').then(module => ({ default: module.QuantLabPage })))
const QuantLabSignalsPage = lazy(() => import('./pages/QuantLabSignalsPage'))
const QuantLabLibraryPage = lazy(() => import('./pages/QuantLabLibraryPage'))
const QuantLabSavedPage = lazy(() => import('./pages/QuantLabSavedPage'))
const QuantLabStrategiesPage = lazy(() => import('./pages/QuantLabStrategiesPage'))
const QuantLabBacktestsPage = lazy(() => import('./pages/QuantLabBacktestsPage'))
const SignalResearchPage = lazy(() => import('./pages/SignalResearchPage').then(module => ({ default: module.SignalResearchPage })))
const MarketStructurePage = lazy(() => import('./pages/MarketStructurePage').then((module) => ({ default: module.MarketStructurePage })))
const SupplyDemandPage = lazy(() => import('./pages/SupplyDemandPage').then((module) => ({ default: module.SupplyDemandPage })))
const OverviewPage = lazy(() => import('./pages/OverviewPage').then((module) => ({ default: module.OverviewPage })))
const EiaSeriesPage = lazy(() => import('./pages/EiaSeriesPage').then((module) => ({ default: module.EiaSeriesPage })))
const EiaOverviewPage = lazy(() => import('./pages/EiaOverviewPage').then((module) => ({ default: module.EiaOverviewPage })))
const EiaSupplyDemandPage = lazy(() => import('./pages/EiaSupplyDemandPage').then((module) => ({ default: module.EiaSupplyDemandPage })))
const CotPage = lazy(() => import('./pages/CotPage').then((module) => ({ default: module.CotPage })))
const CotOverviewPage = lazy(() => import('./pages/CotOverviewPage').then((module) => ({ default: module.CotOverviewPage })))
const JodiPage = lazy(() => import('./pages/JodiPage').then((module) => ({ default: module.JodiPage })))
const JodiProductTradePage = lazy(() => import('./pages/JodiProductTradePage').then((module) => ({ default: module.JodiProductTradePage })))
const RigPage = lazy(() => import('./pages/RigPage').then((module) => ({ default: module.RigPage })))
const MarketPage = lazy(() => import('./pages/MarketPage').then((module) => ({ default: module.MarketPage })))
const SeasonalityPage = lazy(() => import('./pages/SeasonalityPage').then((module) => ({ default: module.SeasonalityPage })))
const ChartsPage = lazy(() => import('./pages/ChartsPage').then((module) => ({ default: module.ChartsPage })))
const ChartGalleryPage = lazy(() => import('./pages/ChartGalleryPage').then((module) => ({ default: module.ChartGalleryPage })))
const PricingPage = lazy(() => import('./pages/PricingPage').then((module) => ({ default: module.PricingPage })))
const ModelPage = lazy(() => import('./pages/ModelPage').then((module) => ({ default: module.ModelPage })))
const EventsPage = lazy(() => import('./pages/EventsPage').then((module) => ({ default: module.EventsPage })))
const CatalystsPage = lazy(() => import('./pages/CatalystsPage').then((module) => ({ default: module.CatalystsPage })))
const EventStudiesPage = lazy(() => import('./pages/EventStudiesPage').then((module) => ({ default: module.EventStudiesPage })))
const PluginPage = lazy(() => import('./plugins/PluginView').then(module => ({ default: module.PluginPage })))
const PluginsPage = lazy(() => import('./plugins/PluginsPage'))
const StoragePage = lazy(() => import('./pages/StoragePage'))
const AiSettingsPage = lazy(() => import('./pages/AiSettingsPage'))
const ApplicationSettingsPage = lazy(() => import('./pages/ApplicationSettingsPage'))
const AppearancePage = lazy(() => import('./pages/AppearancePage'))
const ProviderSettingsPage = lazy(() => import('./pages/ProviderSettingsPage'))
const VolatilityCollectionPage = lazy(() => import('./pages/VolatilityCollectionPage'))
const DataSourcesPage = lazy(() => import('./pages/DataSourcesPage').then((module) => ({ default: module.DataSourcesPage })))
const DataRecoveryPage = lazy(() => import('./pages/DataRecoveryPage').then((module) => ({ default: module.DataRecoveryPage })))
const OptionsFlowPage = lazy(() => import('./pages/OptionsFlowPage').then((module) => ({ default: module.OptionsFlowPage })))
const DeskLandingPage = lazy(() => import('./pages/DeskLandingPage').then((module) => ({ default: module.DeskLandingPage })))
const SubjectPage = lazy(() => import('./pages/SubjectPage').then((module) => ({ default: module.SubjectPage })))
const SectionLandingPage = lazy(() => import('./pages/SectionLandingPage').then((module) => ({ default: module.SectionLandingPage })))
const MarketIntelligencePage = lazy(() => import('./pages/MarketIntelligencePage').then((module) => ({ default: module.MarketIntelligencePage })))

const sectionRoutes = sections.flatMap(section => section.routes ?? [])
const explicitPaths = new Set(sectionRoutes.map(route => route.path))

export function AppRoutes({ catalog }: { catalog: Catalog }) {
  const { navigation: { allAreas }, plugins, loaded } = usePlugins()
  const contributed = plugins.flatMap(plugin => plugin.pages
    .filter(item => item.desk && sections.some(section => section.id === item.desk))
    .map(item => ({ path: pluginContributionPath(plugin.id, item), pluginId: plugin.id, pageId: item.id }))
    .filter(item => !explicitPaths.has(item.path)))
  const embeddedRoutes = <AppRoutes catalog={catalog} />
  return (
    <Routes>
      <Route path="/" element={<MarketPulsePage />} />
      <Route path="/what-changed" element={<OverviewPage />} />
      <Route path="/oil-market" element={<OilMarketPage />} />
      <Route path="/inventories" element={<InventoryIntelPage />} />
      <Route path="/risk" element={<RiskPage />} />
      <Route path="/market-structure" element={<MarketStructurePage />} />
      <Route path="/signals" element={<SignalMonitorPage />} />
      <Route path="/quantlab" element={<QuantLabPage />} />
      <Route path="/quantlab/signals" element={<QuantLabSignalsPage />} />
      <Route path="/quantlab/strategies" element={<QuantLabStrategiesPage />} />
      <Route path="/quantlab/backtests" element={<QuantLabBacktestsPage />} />
      <Route path="/quantlab/library" element={<QuantLabLibraryPage />} />
      <Route path="/quantlab/saved" element={<QuantLabSavedPage />} />
      <Route path="/signals/research" element={<SignalResearchPage />} />
      <Route path="/supply-demand" element={<SupplyDemandPage />} />
      <Route path="/oil-market/evidence/:id" element={<OilEvidencePage />} />
      <Route path="/opec" element={<OpecPage />} />
      <Route path="/energy" element={<EnergyPage />} />
      <Route path="/energy/:section/facilities/:facility" element={<EnergyPage />} />
      <Route path="/energy/:section/:gasSection" element={<EnergyPage />} />
      <Route path="/energy/:section" element={<EnergyPage />} />
      <Route path="/energy/countries/:country" element={<EnergyPage />} />
      <Route path="/energy/countries/:country/:section" element={<EnergyPage />} />
      <Route path="/physical" element={<PhysicalFlowsPage />} />
      <Route path="/gulf-flows" element={<GulfFlowsPage />} />
      <Route path="/tanker-activity" element={<TankerActivityPage />} />
      <Route path="/china-trade" element={<ChinaTradePage />} />
      <Route path="/china-products" element={<ChinaProductsPage />} />
      <Route path="/eia" element={<RouteRedirect to="/eia/crude-stocks" />} />
      <Route path="/eia/global-balance" element={<SteoPage />} />
      <Route path="/eia/overview" element={<EiaOverviewPage />} />
      <Route path="/eia/supply-demand" element={<EiaSupplyDemandPage />} />
      <Route path="/eia/:slug" element={<EiaSeriesPage />} />
      <Route path="/cot" element={<CotOverviewPage />} />
      <Route path="/cot/:instrument/:view" element={<CotPage />} />
      <Route path="/jodi" element={<RouteRedirect to="/jodi/production" />} />
      <Route path="/jodi/product-trade" element={<JodiProductTradePage />} />
      <Route path="/jodi/country/:country" element={<JodiPage />} />
      <Route path="/jodi/:view" element={<JodiPage />} />
      <Route path="/rigs" element={<RouteRedirect to="/rigs/oil" />} />
      <Route path="/rigs/:type" element={<RigPage />} />
      <Route path="/markets" element={<RouteRedirect to="/markets/wti" />} />
      <Route path="/pricing" element={<PricingPage />} />
      <Route path="/seasonality" element={<SeasonalityPage />} />
      <Route path="/charts" element={<ChartsPage />} />
      <Route path="/charts/gallery" element={<ChartGalleryPage />} />
      <Route path="/markets/:market" element={<MarketPage />} />
      <Route path="/options-flow" element={<RouteRedirect to="/options-flow/overview" />} />
      <Route path="/options-flow/:section" element={<OptionsFlowPage />} />
      <Route path="/catalysts" element={<CatalystsPage />} />
      <Route path="/catalysts/:id" element={<CatalystsPage />} />
      <Route path="/events" element={<EventsPage />} />
      <Route path="/settings/plugins" element={<PluginsPage />} />
      <Route path="/plugins/:pluginId/:pageId" element={<PluginPage />} />
      {contributed.map(({ path, pluginId, pageId }) =>
        <Route key={`${pluginId}:${pageId}`} path={path} element={<PluginPage contribution={{ pluginId, pageId }} />} />,
      )}
      <Route path="/storage" element={<StoragePage />} />
      <Route path="/settings/ai" element={<AiSettingsPage />} />
      <Route path="/settings/application" element={<ApplicationSettingsPage />} />
      <Route path="/settings/appearance" element={<AppearancePage />} />
      <Route path="/settings/volatility-collection" element={<VolatilityCollectionPage />} />
      <Route path="/settings/data-sources" element={<ProviderSettingsPage />} />
      <Route path="/data-sources" element={<DataSourcesPage />} />
      <Route path="/data-recovery" element={<DataRecoveryPage />} />
      <Route path="/event-studies" element={<EventStudiesPage />} />
      <Route path="/model" element={<RouteRedirect to="/model/zscores" />} />
      <Route path="/model/:view" element={<ModelPage />} />
      <Route path="/market-intelligence" element={<RouteRedirect to="/market-intelligence/drivers" />} />
      <Route path="/market-intelligence/:section" element={<MarketIntelligencePage />} />
      <Route path="/desk" element={<DeskLandingPage catalog={catalog} />} />
      <Route path="/desk/:area" element={<DeskLandingPage catalog={catalog} />} />
      <Route path="/desk/:area/:subject" element={<SubjectPage catalog={catalog} embeddedRoutes={embeddedRoutes} />} />
      {/* Sections (sections/registry.ts): landings, the landing and subject pages of areas outside /desk, and pages a section adds. */}
      {sectionRoutes.map(route => <Route key={route.path} path={route.path} element={route.element} />)}
      {sections.filter((section) => !allAreas.some((area) => area.base === section.home)).map((section) => <Route
        key={section.home}
        path={section.home}
        element={section.landing ?? <SectionLandingPage
          section={section}
          catalog={catalog}
        />}
      />)}
      {allAreas.filter((area) => area.base).flatMap((area) => [
        explicitPaths.has(area.base!) || contributed.some(item => item.path === area.base) ? null
          : <Route key={area.base} path={area.base} element={<DeskLandingPage catalog={catalog} area={area} />} />,
        <Route
          key={`${area.base}/:subject`}
          path={`${area.base}/:subject`}
          element={<SubjectPage
            catalog={catalog}
            area={area}
            embeddedRoutes={embeddedRoutes}
          />}
        />
      ])}
      <Route path="*" element={loaded ? <RouteRedirect to="/" /> : <LoadingState compact />} />
    </Routes>
  )
}
