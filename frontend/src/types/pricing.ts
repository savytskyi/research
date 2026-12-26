import type { VolatilityCategory } from '../lib/optionsVolatility'
export type PricingSeries = {
  id: string; name: string; unit: string; status: string; latestDate: string | null
  archival: boolean; formula?: string; sourceCode?: string; sourceUrl?: string
  basis?: 'listed_contract' | 'historical_bar'; note?: string; source?: string
}
export type PricingIndex = {
  generatedAt: string; asOf: string; identityNote: string; assumptions: string
  freshnessAsOf?: string; health?: { status: string; error?: string; lastCollection?: { status: string; finishedAt?: string } }
  percentileNote: string; seasonalityNote: string; unavailable: string[]
  collectionMode: string; failures: Array<{ series: string; error: string }>
  liveCurves: { status: string; reason: string | null; source?: string | null; latest?: string | null; priceType?: string | null }; archivalCutoff: string
  series: PricingSeries[]
}
export type PricingHistory = PricingSeries & {
  points: Array<{ date: string; value: number | null; percentile5y: number | null; legs?: Array<string | null>; roll?: boolean }>
  seasonality: Array<{ date: string; value: number; p10: number; p90: number; count: number }>
}
export type PricingCurve = {
  product: string; status: string; unit: string
  curves: Array<{ date: string; contracts: Array<{
    rank: number; value: number | null; deliveryMonth: string | null
    contractSymbol: string | null; rolloverDate: string | null; identityQuality: string; sourceCode: string
  }> }>
}

export type ContractPrice = {
  product: string; exchange: string; contract_id: string; delivery_month: string
  expiration_date: string; identity_source: string; unit: string; price: number | null; price_at: string; chart_price?: number | null
  local_symbol?: string; con_id?: number; rank?: number; expires_at?: string
  price_source?: 'mid' | 'last' | null; quote_status?: string; origin?: string
  bid?: number | null; ask?: number | null; mid?: number | null; last?: number | null; close?: number | null
  volume?: number | null; open_interest?: number | null; bid_size?: number | null; ask_size?: number | null
}
export type ProductAvailability = { status: string; requested: number; priced: number; reason: string | null }
export type SpreadChange = { baselineDate: string | null; value: number | null; roll: boolean; reason: string | null }
export type ContractSnapshot = {
  source: string; observed_at: string; trading_date: string; price_type: 'live' | 'delayed' | 'settlement'
  delay_seconds: number; price_field: string; settlement_status?: string; contracts: ContractPrice[]; curve_warnings?: Record<string, string | null>
  products?: Record<string, ProductAvailability>; quote_basis?: string; settlement_basis?: string
}
export type ContractSpread = {
  id: string;
  name: string;
  category: string;
  unit: string;
  value: number | null;
  reason: string | null
  regime: string | null;
  percentile5y: number | null;
  sampleCount: number
  percentile1y: number | null;
  sampleCount1y: number;
  sameDeliveryMonth: boolean | null;
  changes: Record<string, SpreadChange>
  legs: Array<{ contractId: string; deliveryMonth: string; price: number | null; priceAt: string; multiplier: number } | null>
  history: Array<{
    date: string;
    value: number | null;
    percentile5y: number | null;
    sampleCount: number;
    legs: Array<string | null>;
    roll: boolean;
    reason: string | null
  }>
  seasonality: Array<{ month: number; mean: number; count: number }>
}
export type ContractDashboard = {
  generatedAt: string;
  freshnessAsOf?: string;
  status: string;
  source: string | null;
  latest: ContractSnapshot | null
  liveStaleAfterSeconds?: number;
  settlementStaleAt?: string | null
  marketClosed?: { closedAt: string; reopensAt: string; until: string } | null
  limitation: string | null;
  historyNote: string;
  synchronizationSeconds: number;
  sourceType?: string;
  settlementSessions: number
  health: { status: string; error?: string; finishedAt?: string; sources?: Array<{ source: string; status: string; error?: string }> }
  snapshots: ContractSnapshot[]
  curves: Array<{
    product: string;
    name: string;
    unit: string;
    contracts: ContractPrice[];
    available: number
    target: number;
    complete12: boolean;
    frontRegime: string | null;
    frontSpread: number | null;
    shape: string;
    reason: string | null
    changes: Record<string, {
      sessions: number;
      baselineDate: string | null;
      values: Array<{
        contractId: string;
        value: number | null;
        reason: string | null
      }>
    }>
    availability: ProductAvailability | null
    adjacent: Array<{ near: string; far: string; value: number | null; reason: string | null }>
    slope: number | null;
    curvature: number | null;
    butterfly: number | null;
    rollYield: number | null;
    metricsReason: string | null
  }>
  frontHistory: Record<string, Array<{ date: string; contractId: string; deliveryMonth: string; expirationDate: string; value: number | null; roll: boolean }>>
  spreads: ContractSpread[]
  volatility: Array<{
    id: string;
    category?: VolatilityCategory;
    canonical?: string | null;
    current?: {
      value: number | null;
      price_at: string
    };
    history?: Array<{
      date: string;
      value: number | null
    }>;
    value?: number | null;
    contractId?: string | null;
    note: string
  }>
}

export type DieselCrackLeg = { code: string; deliveryMonth: string | null; price: number; unit: string; priceBbl: number; observed: string }
export type DieselCrackChange = {
  label: string; targetDate: string; baselineDate: string | null; value: number | null
  product: number | null; crude: number | null; roll: boolean; reason: string | null
}
export type DieselCrackSummary = {
  latest: { date: string; value: number; product: DieselCrackLeg; crude: DieselCrackLeg; sameMonth?: boolean; roll: boolean } | null
  latestDate?: string; firstDate?: string; observations?: number; changes?: DieselCrackChange[]; sampleCount5y: number
  median5y?: number; mean5y?: number; p10_5y?: number; p90_5y?: number; min5y?: number; max5y?: number
  percentile5y?: number; deviation5y?: number; ratioToMedian5y?: number | null; zscore5y?: number | null; reason5y?: string
  normalMedian?: number; normalWindow?: [string, string]; normalCount?: number; ratioToNormal?: number | null; reason?: string
}
export type DieselCrackSeasonalRow = {
  week: number; min: number | null; max: number | null; median: number | null; mean: number | null; years: number
  current: number | null; previous: number | null
}
export type DieselCrackSeasonal = {
  rows: DieselCrackSeasonalRow[]; years: number[]; currentYear?: number; previousYear?: number; reason: string | null
  position?: { week: number; value: number; median: number; min: number; max: number; deviation: number; band: 'above' | 'below' | 'within' }
}
export type DieselCrackPoint = {
  date: string; value: number | null; product?: number; crude?: number; legs?: [string, string]; roll?: boolean; reason?: string | null
}
export type DieselCrackBasis = 'spot' | 'futures_settlement' | 'futures_bar'
export type DieselCrackVariant = {
  id: string; name: string; benchmark: 'Brent' | 'WTI'; basis: DieselCrackBasis
  timing: 'differently_timed' | 'same_date_spot' | 'same_month_futures' | 'mixed_months_futures'; timingNote: string
  primary: boolean; proxy: boolean; rule?: 'same_month' | 'front'; productLabel: string; crudeLabel: string; description: string
  source: string; unit: string; status: string; latestDate: string | null; reason: string | null
  summary: DieselCrackSummary; seasonal: DieselCrackSeasonal; points: DieselCrackPoint[]
}
export type DieselCrack = {
  id: 'diesel_crack'; unit: string; asOf: string; primary: string; formula: string
  notes: { stats: string; changes: string; seasonal: string; gross: string }
  unavailable: Array<{ dataset: string; reason: string; options: string }>
  variants: DieselCrackVariant[]
}
