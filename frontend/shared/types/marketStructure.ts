// Market Structure & Spread Intelligence API (market_structure/api.py).

export type SpreadBasis = 'listed' | 'spot' | 'archival'
export type Freshness = 'current' | 'stale' | 'archival' | 'unavailable'

export interface Change {
  value: number | null
  baseline_date: string | null
  target_date?: string
  roll: boolean
  reason: string | null
}

export interface SameContractsChange {
  value: number | null
  baseline_date: string | null
  legs: Array<string | null>
  reason: string | null
}

export interface Percentile { value: number | null; n: number; minimum: number }

export interface BestPercentile { value: number; basis: string; n: number; cross_basis: boolean }

export interface SpreadRow {
  spread: string
  basis: SpreadBasis
  basis_label: string
  ref: string
  construction: string
  available: boolean
  reason: string | null
  name: string | null
  source_code?: string | null
  source_url?: string | null
  unit: string
  freshness: { status: Freshness; age_days: number | null; rule: string | null }
  current?: {
    value: number
    date: string
    observed_at: string | null
    price_type: string
    legs: Array<string | null> | null
    same_delivery: boolean | null
    note: string | null
    timestamp_precision: 'instant' | 'date'
  }
  lot?: { usd: number; basis: string; mcl_usd?: number } | null
  changes?: {
    daily: Change
    weekly: Change
    daily_same_contracts?: SameContractsChange | null
    weekly_same_contracts?: SameContractsChange | null
  }
  percentiles?: Record<'1y' | '5y' | 'full', Percentile>
  seasonal_percentile?: { value: number | null; n: number; window_days: number; basis: string }
  reference_percentile?: { value: number | null; n: number; ref: string; basis: SpreadBasis; window: string; window_end: string; note: string }
  trend?: {
    direction: 'rising' | 'falling' | 'flat' | 'insufficient';
    slope: number | null;
    t: number | null;
    n: number;
    rolls: number;
    start?: string;
    end?: string;
    reason: string | null
  }
  weekly_z?: { value: number | null; std: number | null; n: number; basis: string; reason: string | null }
  best_percentile?: BestPercentile | null
  history?: { first: string | null; last: string; observations: number; rolls: number }
}

export interface SpreadMeta {
  id: string
  label: string
  group: 'wti_calendar' | 'intercommodity' | 'crack' | 'product_calendar' | 'other'
  unit: string
  meaning: string
  gap: string | null
  lot: { product: string; basis: string } | null
  reference: string | null
}

export interface SpreadEntry extends SpreadMeta { primary: SpreadBasis | null; rows: SpreadRow[] }

export interface CurveContract {
  rank: number
  contract_id: string
  local_symbol: string | null
  delivery_month: string
  expiration_date: string
  expires_at: string | null
  days_to_expiry: number | null
  price: number | null
  price_at: string
  quote_status: string | null
  origin: string | null
  /** settlement (futures job close), derived_settlement (options-collector fallback) or live (two-sided quote). */
  quality?: ObservationQuality | null
  multiplier?: number | null
  open_interest: number | null
  volume: number | null
  changes: Record<string, { value: number | null; baseline: string | null; reason: string | null }>
}

export interface CurveHistory {
  date: string
  observed_at: string
  price_type: string
  contracts: Array<{ rank: number; contract_id: string; delivery_month: string; price: number | null }>
}

export type ObservationQuality = 'settlement' | 'derived_settlement' | 'live' | 'mixed'

/** Explicit data state of one product's curve (pricing/contracts.py coverage). */
export interface CurveCoverage {
  state: ObservationQuality | 'stale' | 'closed' | 'not_entitled' | 'not_collected' | 'unavailable'
  reason: string | null
  latestSettlement: string | null
  settlementQuality: ObservationQuality | null
  latestLive: string | null
  collectorStatus: string | null
  collectorRun: string | null
  transfer: { via: string; collector: string | null; received_at: string | null } | null
}

export interface ContractSpec { label: string; size: number; size_unit: string; quote: string; tick: number }

export interface CurveProduct {
  product: string
  name: string
  unit: string
  available: boolean
  reason: string | null
  contract?: ContractSpec
  shape?: string
  front_regime?: string | null
  front_spread?: number | null
  priced?: number
  listed?: number
  complete12?: boolean
  adjacent?: Array<{ near: string; far: string; value: number | null; reason: string | null }>
  slope?: number | null
  curvature?: number | null
  butterfly?: number | null
  roll_yield?: number | null
  contracts?: CurveContract[]
  tenor_changes?: Array<{ rank: number; value: number | null; baseline: string | null; baseline_contract: string | null; roll: boolean }>
  history?: CurveHistory[]
  rolls?: Array<{ date: string; from_contract: string; to_contract: string }>
  expiry_note?: string | null
  price_type?: string | null
  observed_at?: string | null
  trading_date?: string | null
  coverage?: CurveCoverage
}

export interface CurveView {
  available: boolean
  reason?: string
  products: CurveProduct[]
  status?: string
  limitation?: string | null
  source?: string | null
  sessions?: number
  note?: string
}

export interface Note { id: string; topic: 'structure' | 'products' | 'regional' | 'quality'; severity: 'info' | 'warning'; text: string }

export type StructureReading = 'bullish' | 'bearish' | 'neutral' | 'unknown'

export interface Reading {
  reading: StructureReading
  reason: string | null
  state?: string
  front?: string
  date?: string
  observed_at?: string | null
  value?: number
  percentile?: BestPercentile | null
  depth?: number | null
}

export interface Interpretation {
  notes: Note[]
  backwardation: Record<'cl1_cl2' | 'cl1_cl6', { state: string; value?: number; move?: number | null; text: string }>
  front: { state: string; percentile: BestPercentile | null; concentration: number | null; butterfly: number | null }
  products: Record<string, { value: number; basis?: string; date?: string; move?: number | null; percentile?: number | null; change?: number | null }>
  reading: Reading
}

export interface SideReading {
  sign: -1 | 0 | 1
  decisive: boolean
  text: string
  freshness: string
  value: number | null
  unit: string | null
  percentile?: number | null
}

export interface FundamentalReading extends SideReading { period: string | null; observed_at: string | null }
export interface MarketReading extends SideReading {
  date: string;
  observed_at: string | null;
  basis: SpreadBasis;
  basis_label: string;
  cross_basis: boolean;
  z?: number
}

export interface HistoryTest {
  available: boolean
  reason?: string
  rho?: number
  n?: number
  basis?: SpreadBasis
  ref?: string
  start?: string
  end?: string
  support?: 'supportive' | 'weak' | 'none' | 'contrary'
  expected_sign?: number
  points?: Array<{ date: string; x: number; y: number }>
  note?: string
}

export type Agreement = 'agree' | 'disagree' | 'neutral' | 'unavailable'
export type Strength = 'strong' | 'moderate' | 'weak' | 'insufficient'

export interface MatrixRow {
  id: string
  title: string
  kind: 'level' | 'change'
  spread: string
  spread_label: string
  rationale: string
  expected_sign: number
  fundamental: FundamentalReading | null
  market: MarketReading | null
  history: HistoryTest
  agreement: Agreement
  strength: Strength
  score: number | null
  reasons: string[]
}

export interface MatrixSummary {
  counts: Record<Agreement, number>
  overall: 'confirming' | 'diverging' | 'mixed' | 'insufficient'
  rule: string
}

export interface MarketStructureOverview {
  generated_at: string
  as_of: string
  spreads: SpreadEntry[]
  curve: CurveView
  interpretation: Interpretation
  matrix: MatrixRow[]
  matrix_summary: MatrixSummary
  sources: Array<{ id: string; label: string; status: string; latest: string | null; detail: string | null; link: string }>
  problems: string[]
  gaps: Array<{ id: string; spread: string; basis: SpreadBasis | null; reason: string }>
  caveat: string
  contracts: Record<string, ContractSpec>
  documentation: string
}

export interface Distribution {
  summary: { n: number; min: number; p10: number; p25: number; median: number; p75: number; p90: number; max: number; mean: number; std: number | null } | null
  histogram: Array<{ low: number; high: number; count: number }>
  start: string | null
  end: string
}

export interface SpreadDetail {
  spread: SpreadMeta
  basis: SpreadBasis
  bases: SpreadBasis[]
  row: SpreadRow
  distributions: Record<string, Distribution>
  seasonality: Array<{ month: number; n: number; min: number; p10: number; p25: number; median: number; p75: number; p90: number; max: number; mean: number }>
  seasonal_position: { month: number; percentile: number | null; stats: { median: number; p10: number; p90: number } | null }
  history: Array<{ date: string; value: number; legs: Array<string | null> | null; roll: boolean | null; live: boolean }>
  downsampled: boolean
  note: string
}

/** /api/market-structure/signals, consumed by Market Pulse. */
export interface MarketStructureSignals {
  as_of: string
  link: string
  reading: Reading
  summary: MatrixSummary
  backwardation: Interpretation['backwardation']
  front: Interpretation['front']
  divergences: Array<{ id: string; title: string; strength: Strength; fundamental: string; market: string }>
  confirmations: Array<{ id: string; title: string; strength: Strength }>
  listed: { status: string | null; sessions: number | null; limitation: string | null }
  caveat: string
}

/** /api/market-structure/calendar: M1 − Mn from IBKR historical daily TRADES closes (pricing/build.py BAR_SPREADS). */
export type CalendarPoint = {
  date: string; value: number | null; m1: number | null; far: number | null
  legs: string[]; localSymbols: string[]; conIds: number[]; expirations: string[]
  roll: boolean; rolledFrom: string | null; reason: string | null
}
export type CalendarSeries = {
  id: string; product: 'CL' | 'BZ'; ranks: 2 | 6 | 12; label: string; status: string
  firstDate: string | null; latestDate: string | null; sessions: number; reason: string | null; note: string | null
  points: CalendarPoint[]
}
export type CalendarSpreads = { generated_at: string; unit: string; basis: 'historical_bar'; source: string; note: string; series: CalendarSeries[] }
