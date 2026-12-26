import type { NaturalGasFundamentals, OilFundamentals } from '../types/oilFundamentals'
import type { PhysicalResponse } from '../../shared/types/physical'
import type { ProductTradeResponse } from '../../shared/types/jodiProductTrade'
import type { EiOilTradeResponse } from '../../shared/types/eiOilTrade'
import type { GlobalTradeBilateral, GlobalTradeCountry, GlobalTradeOverview, GlobalTradeRelevance } from '../../shared/types/globalTrade'
import type { ChangeWindow, WhatChangedResponse } from '../../shared/types/whatChanged'
import type { CachedMarketPulse, MarketPulseResponse, PulseHorizon, SignalSeries } from '../../shared/types/marketPulse'
import type { IntelligenceResponse } from '../../shared/types/intelligence'
import type { SteoBalancePage } from '../../shared/lib/globalBalance'
import type { PricingSeriesPayload } from './wtiStructure'
import type { ForwardCurvePayload } from './forwardCurve'
import type { HormuzResponse } from '../../shared/lib/hormuz'
import type { GulfShippingResponse } from '../../shared/lib/gulfShipping'
import type { MonthlyPoint } from './usProduction'
import type { IntlSeries } from './countryProduction'
import type { ChinaBalance, EuCrude, EuCrudeBreakdown, GlobalStocks, InventoryOverview, JodiBasket, RegionalCrude, RegionalProducts, SeasonalChart, UsInventoryDetail, WtiBigFour } from '../../shared/types/inventoryIntel'
import type { CalendarSpreads, MarketStructureOverview, SpreadDetail } from '../../shared/types/marketStructure'
import type { WtiXop } from '../types/wtiXop'
import type { Seasonality, SeasonalityComparison } from '../types/seasonality'
import type { BuildDrawDataset, BuildDrawIndex } from '../types/buildDraw'
import type { WeeklyPriceResponse } from '../../shared/lib/weeklyPrice'
import type { PositioningModel } from '../types/positioningModel'
import type { Curve as ResearchCurve, PositioningResearch } from '../types/positioningResearch'
import type { Curve as HedgerCurve, InventoryHedger } from '../types/inventoryHedger'
import type { SupplyDemandCountry, SupplyDemandOverview } from '../../shared/types/supplyDemand'
import type { SouthAmericaCrudeExports } from '../../shared/types/southAmericaCrude'
import type { SouthAmericaProductionExports } from '../../shared/types/southAmericaProductionExports'
import type {
  ChinaProductsResponse,
  ChinaTradeResponse,
  CotInstrument,
  CotPoint,
  JodiResponse,
  RigPoint,
  SeriesResponse,
  TimePoint
} from '../../shared/types/data'
import { cachedJson, fetchApi, fetchJson, readJson, withTimeout } from './http.ts'

const get = cachedJson({ ttlMs: 5 * 60_000, maxEntries: 250 })

export const api = {
  physical: async (signal?: AbortSignal): Promise<PhysicalResponse> => {
    // The browser revalidates its copy: unchanged data answer 304 with a new Date.
    const response = await fetchApi('/api/physical', { cache: 'no-cache', signal: withTimeout(30_000, signal) })
    const data = await readJson<Omit<PhysicalResponse, 'loadedAt'>>(response, 'Physical datasets could not be loaded', signal)
    return { ...data, loadedAt: new Date(response.headers.get('Date') ?? Date.now()).toISOString() }
  },
  /** Never cached: the feed combines live market data with the latest releases. */
  whatChanged: async (window: ChangeWindow, signal?: AbortSignal): Promise<WhatChangedResponse> => {
    return fetchJson(
      `/api/what-changed?window=${window}`,
      {
        cache: 'no-store',
        signal: withTimeout(90_000, signal),
        failure: 'What-changed feed could not be loaded'
      }
    )
  },
  /** Never cached: combines the change feed, market signals and the release calendar at request time. */
  marketPulse: async (horizon: PulseHorizon, signal?: AbortSignal): Promise<MarketPulseResponse> => {
    return fetchJson(
      `/api/market-pulse?horizon=${horizon}`,
      {
        cache: 'no-store',
        signal: withTimeout(120_000, signal),
        failure: 'Market Pulse could not be loaded'
      }
    )
  },
  /** The last-known-good summary of this horizon exactly as computed (null when there is none), returned at once; the
   *  server starts a fresh computation that marketPulse() shares (server/pulseCache.ts). */
  marketPulseCached: async (horizon: PulseHorizon, signal?: AbortSignal, refresh = true): Promise<CachedMarketPulse> => {
    return fetchJson(
      `/api/market-pulse?horizon=${horizon}&cached=1${refresh ? '' : '&refresh=0'}`,
      {
        cache: 'no-store',
        signal: withTimeout(30_000, signal),
        failure: 'Last Market Pulse summary could not be loaded'
      }
    )
  },
  /** One published /api/pricing series (checksum-verified by the server), for the Market Pulse WTI structure chart. */
  pricingSeries: (id: string, signal?: AbortSignal) => get<PricingSeriesPayload>(`/api/pricing?series=${encodeURIComponent(id)}`, signal),
  /** Listed CL/BZ forward curves M+0..M+36: latest, 1 week and 1 month ago (pricing/forward_curve.py). */
  forwardCurve: (signal?: AbortSignal) => get<ForwardCurvePayload>('/api/pricing?curve=forward', signal),
  /** One prepared STEO release, for the Market Pulse global balance chart's release selector. */
  steoRelease: (vintage: string, signal?: AbortSignal) => get<SteoBalancePage>(`/api/steo?vintage=${encodeURIComponent(vintage)}`, signal),
  /** Shared conclusions and disagreements: the same objects Market Pulse shows. */
  intelligence: async (signal?: AbortSignal): Promise<IntelligenceResponse> => {
    return fetchJson('/api/intelligence', { cache: 'no-store', signal: withTimeout(120_000, signal), failure: 'Intelligence readings could not be loaded' })
  },
  /** Inventory Intelligence; as_of gives the point-in-time view. */
  supplyDemandOverview: (asOf: string | null, signal?: AbortSignal) =>
    get<SupplyDemandOverview>(`/api/supply-demand/overview${asOf ? `?as_of=${asOf}` : ''}`, signal),
  supplyDemandCountry: (iso2: string, asOf: string | null, signal?: AbortSignal) =>
    get<SupplyDemandCountry>(`/api/supply-demand/country?country=${encodeURIComponent(iso2)}${asOf ? `&as_of=${asOf}` : ''}`, signal),
  inventoryOverview: (window: number, asOf: string | null, provenance?: string, signal?: AbortSignal) =>
    get<InventoryOverview>(`/api/inventory-intel/overview?window=${window}${asOf ? `&as_of=${asOf}${provenance ? `&provenance=${provenance}` : ''}` : ''}`, signal),
  inventorySeasonal: (metric: string, window: number, year: number | null, asOf: string | null, provenance?: string, signal?: AbortSignal) =>
    get<SeasonalChart>(`/api/inventory-intel/seasonal?metric=${encodeURIComponent(metric)}&window=${window}${year ? `&year=${year}` : ''}${asOf ? `&as_of=${asOf}${provenance ? `&provenance=${provenance}` : ''}` : ''}`, signal),
  jodiBasket: (product: string, window: number, end: string | null, signal?: AbortSignal) =>
    get<JodiBasket>(`/api/inventory-intel/jodi_basket?product=${encodeURIComponent(product)}&window=${window}${end ? `&end=${end}` : ''}`, signal),
  usInventoryDetail: (signal?: AbortSignal) => get<UsInventoryDetail>('/api/inventory-intel/us_detail', signal),
  regionalProducts: (signal?: AbortSignal) => get<RegionalProducts>('/api/inventory-intel/regional_products', signal),
  /** EU-27 crude oil inventories from Eurostat member-state stocks (inventory_intel/eu_crude.py). */
  euCrude: (signal?: AbortSignal) => get<EuCrude>('/api/inventory-intel/eu_crude', signal),
  /** EU-27 crude: commercial vs EU emergency stocks (inventory_intel/eu_crude_breakdown.py). */
  euCrudeBreakdown: (signal?: AbortSignal) => get<EuCrudeBreakdown>('/api/inventory-intel/eu_crude_breakdown', signal),
  /** US, EU-27, Japan and China crude stocks vs their own seasonal history (inventory_intel/regional_crude.py). */
  regionalCrude: (signal?: AbortSignal) => get<RegionalCrude>('/api/inventory-intel/regional_crude', signal),
  buildDrawIndex: (signal?: AbortSignal) => get<BuildDrawIndex>('/api/inventory-intel/build_draw', signal),
  buildDraw: (dataset: string, signal?: AbortSignal) => get<BuildDrawDataset>(`/api/inventory-intel/build_draw?dataset=${encodeURIComponent(dataset)}`, signal),
  /** EIA STEO world implied stock change: observed OECD stocks vs the unobserved residual (inventory_intel/global_stocks.py). */
  globalStocks: (asOf?: string | null, signal?: AbortSignal) => get<GlobalStocks>(`/api/inventory-intel/global_stocks${asOf ? `?as_of=${asOf}` : ''}`, signal),
  wtiBigFour: (signal?: AbortSignal) => get<WtiBigFour>('/api/inventory-intel/wti_big_four', signal),
  /** WTI futures vs XOP ETF period returns (pricing/wti_xop.py). */
  wtiXop: (signal?: AbortSignal) => get<WtiXop>('/api/pricing/wti-xop', signal),
  seasonality: (signal?: AbortSignal) => get<Seasonality>('/api/pricing/seasonality', signal),
  seasonalityExcluding: (year: number, signal?: AbortSignal) => get<SeasonalityComparison>(`/api/pricing/seasonality?exclude=${year}`, signal),
  /** This week / last week intraday oil price (15-min bars, pricing/futures_intraday.py). */
  weeklyPrice: (product: string, signal?: AbortSignal) => get<WeeklyPriceResponse>(`/api/pricing/week-price?product=${encodeURIComponent(product)}`, signal),
  /** Managed Money Momentum Model. */
  positioningModel: (signal?: AbortSignal) => get<PositioningModel>('/api/positioning-model', signal),
  positioningResearch: (signal?: AbortSignal) => get<PositioningResearch>('/api/positioning-research?provenance=reconstructed', signal),
  positioningResearchCurve: (test: string, signal?: AbortSignal) => get<ResearchCurve>(`/api/positioning-research/curve?provenance=reconstructed&test=${encodeURIComponent(test)}`, signal),
  /** Inventory hedger behaviour study. */
  inventoryHedger: (signal?: AbortSignal) => get<InventoryHedger>('/api/inventory-hedger?provenance=reconstructed', signal),
  inventoryHedgerCurve: (test: string, signal?: AbortSignal) => get<HedgerCurve>(`/api/inventory-hedger/curve?provenance=reconstructed&test=${encodeURIComponent(test)}`, signal),
  /** China crude imports, production, refinery processing and the implied stock change model residual. */
  chinaBalance: (signal?: AbortSignal) => get<ChinaBalance>('/api/inventory-intel/china_balance', signal),
  /** Market Structure & Spread Intelligence. */
  marketStructure: (signal?: AbortSignal) => get<MarketStructureOverview>('/api/market-structure/overview', signal),
  marketStructureSpread: (id: string, basis: string | null, signal?: AbortSignal) =>
    get<SpreadDetail>(`/api/market-structure/spread?id=${encodeURIComponent(id)}${basis ? `&basis=${encodeURIComponent(basis)}` : ''}`, signal),
  /** WTI and Brent (NYMEX BZ) M1 − M2/M6/M12 from IBKR historical daily bar closes. */
  marketStructureCalendar: (signal?: AbortSignal) => get<CalendarSpreads>('/api/market-structure/calendar', signal),
  /** Statistics history of one market-signals series. */
  signalSeries: (key: string, signal?: AbortSignal) => get<SignalSeries>(`/api/market-signals/series?key=${encodeURIComponent(key)}&history=260`, signal),
  chinaTrade: (signal?: AbortSignal) => get<ChinaTradeResponse>('/api/china-trade', signal),
  chinaProducts: (signal?: AbortSignal) => get<ChinaProductsResponse>('/api/china-products', signal),
  catalog: (signal?: AbortSignal) => get<{ groups: Record<string, string[]> }>('/api/catalog', signal),
  eia: (id: string, signal?: AbortSignal) => get<SeriesResponse>(`/api/eia/${id}`, signal),
  /** One prepared EIA petroleum history (current generation), e.g. MCRFPUS2 with its published MoM/YoY. */
  eiaPetroleumSeries: (id: string, signal?: AbortSignal) => get<{
    meta: Record<string, unknown> & {
      unit?: string;
      note?: string;
      source_url?: string;
      publication_status?: string
    };
    points: MonthlyPoint[]
  }>(`/api/eia-petroleum?id=${encodeURIComponent(id)}`, signal),
  /** One checksum-verified EIA International history (current generation), e.g. monthly_57_1_RUS. */
  eiaInternationalSeries: (id: string, signal?: AbortSignal) => get<IntlSeries>(`/api/eia-international?id=${encodeURIComponent(id)}`, signal),
  fred: (id: string, signal?: AbortSignal) => get<SeriesResponse>(`/api/fred/${id}`, signal),
  rigs: (signal?: AbortSignal) => get<SeriesResponse<RigPoint>>('/api/rigs', signal),
  /** PortWatch Hormuz transits and NGA Gulf-area warnings for the Market Pulse Hormuz section. */
  hormuz: (signal?: AbortSignal) => get<HormuzResponse>('/api/hormuz', signal),
  /** Hormuz & Gulf Oil Flows page (full history) and the Market Pulse summary (latest weeks only); one calculation. */
  hormuzShipping: (view: 'full' | 'summary' = 'full', signal?: AbortSignal) => get<GulfShippingResponse>(`/api/hormuz/shipping${view === 'summary' ? '?view=summary' : ''}`, signal),
  cot: (id: string, signal?: AbortSignal) => get<SeriesResponse<CotPoint>>(`/api/cot/${id}`, signal),
  cotCatalog: (signal?: AbortSignal) => get<{ instruments: CotInstrument[] }>('/api/cot/catalog', signal),
  jodi: (id: string, country?: string, signal?: AbortSignal) => get<JodiResponse>(
    `/api/jodi/${id}${country ? `?country=${encodeURIComponent(country)}` : ''}`, signal
  ),
  /** JODI refined-product imports/exports for one country and product group. */
  jodiProductTrade: (country: string, product: string, signal?: AbortSignal) => get<ProductTradeResponse>(
    `/api/jodi-product-trade?country=${encodeURIComponent(country)}&product=${encodeURIComponent(product)}`, signal
  ),
  /** Energy Institute annual oil trade between trade areas; filters: dataset, flow, area, origin, destination, product, unit, year. */
  eiOilTrade: (filters: Record<string, string> = {}, signal?: AbortSignal) => get<EiOilTradeResponse>(
    `/api/ei-oil-trade${Object.keys(filters).length ? `?${new URLSearchParams(filters)}` : ''}`, signal
  ),
  /** Global Oil Trade Flows (server/globalTrade.ts): JODI rankings and baskets, one country, customs bilateral flows, highlights. */
  globalTradeOverview: (month?: string, signal?: AbortSignal) => get<GlobalTradeOverview>(`/api/global-trade/overview${month ? `?month=${encodeURIComponent(month)}` : ''}`, signal),
  globalTradeCountry: (country: string, signal?: AbortSignal) => get<GlobalTradeCountry>(`/api/global-trade/country?country=${encodeURIComponent(country)}`, signal),
  globalTradeBilateral: (country: string, product: string, signal?: AbortSignal) => get<GlobalTradeBilateral>(
    `/api/global-trade/bilateral?country=${encodeURIComponent(country)}&product=${encodeURIComponent(product)}`, signal
  ),
  globalTradeRelevance: (signal?: AbortSignal) => get<GlobalTradeRelevance>('/api/global-trade/relevance', signal),
  /** South American crude oil exports by country (server/southAmericaCrude.ts): JODI, then Comtrade fallback. */
  southAmericaCrude: (signal?: AbortSignal) => get<SouthAmericaCrudeExports>('/api/south-america-crude-exports', signal),
  /** Brazil, Guyana, Venezuela crude production vs. exports (server/southAmericaProductionExports.ts). */
  southAmericaProductionExports: (signal?: AbortSignal) => get<SouthAmericaProductionExports>('/api/south-america-production-exports', signal),
  model: (signal?: AbortSignal) => get<SeriesResponse<TimePoint>>('/api/model', signal),
  oilFundamentals: (signal?: AbortSignal) => get<OilFundamentals>('/api/oil-fundamentals', signal),
  naturalGasFundamentals: (signal?: AbortSignal) => get<NaturalGasFundamentals>('/api/natural-gas-fundamentals', signal),
  features: (signal?: AbortSignal) => get<SeriesResponse<TimePoint>>('/api/features', signal)
}
