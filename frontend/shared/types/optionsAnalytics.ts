import type { ChainAnalyticsResult } from './optionsGamma'
// Responses of /api/options/<endpoint> (options/api.py over options/analytics; see docs/options-api.md).
// Every comparison names its resolved snapshot; a missing one is status 'no_data' with a reason, never substituted.
import type { IvTermResponse } from './ivTerm.ts'
import type { OptionsGammaResponses } from './optionsGamma.ts'

export type OptionsSide = 'calls' | 'puts' | 'combined'
export type OptionsPreset = 'prior' | 'previous' | '1w' | '1m'
export type OptionsDataStatus = 'ok' | 'no_data'
export type OptionsUnavailable = { status: 'unavailable'; detail: string }

export type OptionsCompleteness = { data: number | null; oi: number | null; volume: number | null; iv: number | null; gamma: number | null }

export type OptionsSnapshot = {
  run_id: number
  expiry_id: number
  trading_date: string
  captured_at: string
  future_price: number | null
  contracts: number
  with_data: number
  with_oi: number
  with_volume: number
  with_iv: number
  with_gamma: number
  completeness: OptionsCompleteness
}

export type OptionsResolution = {
  preset: string
  status: OptionsDataStatus
  requested_date: string | null
  requested_at: string | null
  snapshot: OptionsSnapshot | null
  reason: string | null
  key?: string
}

export type OptionsExpiryInfo = {
  expiry_id: number
  future: string
  future_con_id: number
  future_multiplier?: number | null
  future_price_magnifier?: number | null
  future_currency?: string | null
  future_expiry: string
  trading_class: string
  expiry: string
  multiplier: number | null
}

type Envelope = { status: OptionsDataStatus; expiry: OptionsExpiryInfo; warnings: string[] }
type Snapshots<K extends string> = { snapshots: Record<K, OptionsResolution> }
type Sided<T extends string, V> = { [K in `${'call' | 'put' | 'total'}_${T}`]: V }

export type OptionsFuture = {
  con_id: number
  symbol: string
  local_symbol: string
  contract_month: string | null
  last_trade_date: string
  multiplier: number | null
  trading_class: string | null
  expiries: number
  expiries_with_data: number
  latest_captured_at: string | null
  expired: boolean
  tracked: boolean
  position: number | null
  position_label: string
}
export type OptionsFuturesResponse = {
  price_unit?: string; exercise_styles?: Record<string, string>
  symbol: string; on: string; status: OptionsDataStatus; futures: OptionsFuture[]
}

export type OptionsExpiry = {
  expiry_id: number
  trading_class: string
  expiry: string
  exchange: string
  multiplier: number | null
  declared_strike_count: number | null
  contracts: number
  snapshots: number
  dte: number
  expired: boolean
  monthly: boolean
  latest_snapshot: OptionsSnapshot | null
}
export type OptionsExpiriesResponse = {
  future: Omit<OptionsFuture, 'expiries' | 'expiries_with_data' | 'latest_captured_at' | 'expired' | 'tracked' | 'position' | 'position_label'>;
  on: string;
  status: OptionsDataStatus;
  expiries: OptionsExpiry[]
}

export type OptionsSnapshotRow = Omit<OptionsSnapshot, 'expiry_id'> & {
  expiry_id: number
  first_captured_at: string
  usable: boolean
  run: {
    status: string; started_at: string; finished_at: string | null; contracts_requested: number | null
    complete_count: number | null; partial_count: number | null; failed_count: number | null; market_data_type: number | null
    bid_ask_coverage: number | null; iv_coverage: number | null; greeks_coverage: number | null
    oi_coverage: number | null; volume_coverage: number | null; error: string | null
  }
}
export type OptionsSnapshotsResponse = {
  status: OptionsDataStatus; expiry: OptionsExpiryInfo
  presets: Record<'current' | OptionsPreset, OptionsResolution>
  snapshots: OptionsSnapshotRow[]
  history: { captures: number; sessions: number; first_session: string | null; last_session: string | null }
  next_cursor: string | null
}

/** IV candidates, OI and volume of one contract behind a smile point. */
export type OptionsIvDetail = { model_iv: number | null; bid_iv: number | null; ask_iv: number | null; open_interest: number | null; volume: number | null }
export type OptionsSmilePoint = {
  x: number; strike: number; moneyness_pct: number; iv: number; quoted: boolean
  /** OTM curve: the side(s) the point was built from. */
  source_right?: 'C' | 'P' | 'blend'
  contracts?: (OptionsIvDetail & { right: 'C' | 'P'; iv: number | null; iv_source: string | null })[]
  /** Per-right curves. */
  iv_source?: string
} & Partial<OptionsIvDetail>
export type OptionsSmileSeries = {
  key: string; label: string; status: OptionsDataStatus; requested_date: string | null; requested_at: string | null
  reason: string | null; snapshot: OptionsSnapshot | null; duplicate_of: string | null
  future_price: number | null; atm_iv: number | null
  curves: Partial<Record<'otm' | 'calls' | 'puts', OptionsSmilePoint[]>>
}
export type OptionsSmileResponse = Envelope & {
  mode: 'otm' | 'calls' | 'puts' | 'both'; x_mode: 'strike' | 'moneyness'; x_label: string; atm_band: number
  series: OptionsSmileSeries[]
}

type StrikeEnvelope<K extends string> = Envelope & Snapshots<K> & { future_price: number | null }
type StrikeBase = { strike: number; moneyness_pct: number | null }

export type OptionsOiStrike = StrikeBase & Sided<'oi' | 'oi_compare' | 'oi_change' | 'oi_change_pct', number | null> & Sided<'oi_change_flag', string | null>
export type OptionsOiResponse = StrikeEnvelope<'current' | 'comparison'> & { comparison_issue?: string | null; notes: string[]; strikes: OptionsOiStrike[] }

export type OptionsVolumeStrike = StrikeBase & Sided<'volume' | 'volume_avg' | 'volume_spike' | 'volume_oi', number | null>
  & Sided<'volume_avg_count', number> & Sided<'volume_spike_flag', string | null>
export type OptionsVolumeResponse = StrikeEnvelope<'current'> & {
  baseline: { lookback: number; min_periods: number; min_baseline_volume: number; snapshots: number; trading_dates: string[] }
  notes: string[]; strikes: OptionsVolumeStrike[]
}

type GexField = 'gamma_oi' | 'gross_gamma_exposure' | 'signed_gex_proxy'
export type OptionsGexStrike = StrikeBase & { call_gamma: number | null; put_gamma: number | null }
  & Sided<GexField | `${GexField}_compare` | `${GexField}_change`, number | null>
export type OptionsGexDefinitions = Record<'gamma' | 'gamma_oi' | 'gross_gamma_exposure' | 'signed_gex_proxy', string> & { gex_move: number }
export type OptionsGexResponse = StrikeEnvelope<'current' | 'comparison'> & {
  multiplier: number | null;
  definitions: OptionsGexDefinitions;
  strikes: OptionsGexStrike[]
}

export type OptionsChainRow = {
  strike: number; right: 'C' | 'P'; local_symbol: string | null; moneyness_pct: number | null
  open_interest: number | null; volume: number | null; volume_oi?: number | null; volume_avg: number | null; volume_avg_count: number
  volume_spike: number | null; volume_spike_flag: string | null; volume_change_matched?: number | null; iv: number | null; iv_source: string | null
  bid?: number | null; ask?: number | null; last?: number | null; midpoint?: number | null; multiplier?: number | null
  price_magnifier?: number | null; currency?: string | null
  theta?: number | null; vega?: number | null; market_data_type?: number | null; captured_at?: string; last_tick_at?: string | null; status?: string
  delta: number | null; gamma: number | null; gamma_oi: number | null; gross_gamma_exposure: number | null; signed_gex_proxy: number | null
} & { [K in `oi_change_${OptionsPreset}` | `iv_change_vol_points_${OptionsPreset}`]: number | null } & { [K in `oi_change_flag_${OptionsPreset}`]: string | null }
export type OptionsChainResponse = Envelope & Snapshots<'current' | OptionsPreset> & {
  freshness?: OptionsFreshness; quote_age_limit_seconds?: number; oi_trading_date?: string | null
  baseline: OptionsVolumeResponse['baseline']; definitions: OptionsGexDefinitions; notes: string[]; contracts: OptionsChainRow[]; analytics?: ChainAnalyticsResult | null
}

export type OptionsMoverRow = {
  rank: number; rank_value: number; strike: number; right: 'C' | 'P' | null; local_symbol: string | null
  moneyness_pct: number | null; open_interest: number | null; oi_compare: number | null; oi_change: number | null
  oi_change_pct: number | null; volume: number | null; volume_avg: number | null; volume_spike: number | null
  iv: number | null; iv_change_vol_points: number | null; gamma_oi: number | null
  gross_gamma_exposure: number | null; signed_gex_proxy: number | null
}
export type OptionsMoversResponse = Envelope & Snapshots<'current' | 'comparison'> & {
  side: OptionsSide;
  against: OptionsPreset
  rankings: Record<string, {
    label: string;
    field: string;
    status: 'ok' | 'empty' | 'no_data' | 'no_comparison' | 'insufficient_history';
    rows: OptionsMoverRow[]
  }>
}

export type OptionsHistoryPoint = {
  run_id: number; trading_date: string; captured_at: string; future_price: number | null; moneyness: number | null
  open_interest: number | null; volume: number | null; iv: number | null; iv_source: string | null
  delta: number | null; gamma: number | null; theta: number | null; vega: number | null
  gamma_oi: number | null; gross_gamma_exposure: number | null; signed_gex_proxy: number | null
  bid: number | null; ask: number | null; last?: number | null; midpoint?: number | null; observation_status: string
}
export type OptionsStrikeHistoryResponse = Omit<Envelope, 'warnings'> & {
  contract: { contract_id: number; con_id: number; local_symbol: string; trading_class: string; strike: number; right: 'C' | 'P' }
  range: { start: string | null; end: string | null }
  coverage: { expiry_snapshots: number; observed: number; missing: number }
  definitions: OptionsGexDefinitions
  points: OptionsHistoryPoint[]
}

export type OptionsHeatmapMetric = 'oi' | 'oi_change' | 'volume' | 'volume_spike' | 'iv' | 'iv_change' | 'gamma_oi' | 'gross_gamma_exposure' | 'signed_gex_proxy'
export type OptionsHeatmapResponse = Omit<Envelope, 'warnings'> & {
  metric: OptionsHeatmapMetric; side: OptionsSide; granularity: 'daily' | 'snapshot'; unit: string
  range: { start: string; end: string | null }
  dates: string[]
  columns: { run_id: number; trading_date: string; captured_at: string; future_price: number | null; completeness: OptionsCompleteness }[]
  strikes: number[]
  /** values[strikeIndex][dateIndex] */
  values: (number | null)[][]
  value_range: { min: number; max: number } | null
  definitions: OptionsGexDefinitions | null
}

export type OptionsSummary = Record<
  'future_price' | 'atm_iv' | 'call_oi' | 'put_oi' | 'total_oi' | 'put_call_oi_ratio' | 'call_volume' | 'put_volume'
  | 'total_volume' | 'put_call_volume_ratio' | 'gamma_oi' | 'gross_gamma_exposure' | 'signed_gex_proxy'
  | 'call_gross_gamma_exposure' | 'put_gross_gamma_exposure', number | null>
export type OptionsTopStrike = {
  rank: number;
  strike: number;
  moneyness_pct: number | null;
  value: number;
  call: number | null;
  put: number | null;
  signed_gex_proxy: number | null
}
/** Last scheduled options sync (state/options_pipeline_<SYMBOL>.json); also records gateway failures that leave no run. */
export type OptionsPipelineAttempt = {
  status: string
  started_at: string | null
  finished_at: string | null
  run_id: number | null
  trading_date: string | null
  as_of: string | null
  error: string | null
  window: string | null
}

/** How current the selected expiry's data is (overview `freshness`). */
export type OptionsFreshness = {
  latest_captured_at: string | null
  latest_trading_date: string | null
  age_hours: number | null
  /** Most recent schedule window that has ended (config pipeline.windows); stale = latest snapshot predates its start. */
  expected_window: { name: string; start: string; end: string } | null
  stale: boolean
  replay: boolean
  /** Completed snapshots of this expiry; history = more than one, i.e. a comparison can exist. */
  snapshots: number
  history: boolean
  last_attempt: OptionsPipelineAttempt | null
  last_success: OptionsPipelineAttempt | null
}

export type OptionsOverviewResponse = Envelope & Snapshots<'current' | 'comparison'> & {
  freshness?: OptionsFreshness
  dte: number | null
  summary: OptionsSummary | null
  comparison: OptionsSummary | null
  changes: OptionsSummary | null
  comparison_coverage?: {
    oi: number; volume: number
    gross_gamma_exposure?: { compared: number; excluded: Record<string, number> }
  } | null
  coverage: Record<'contracts' | 'call_oi' | 'put_oi' | 'call_volume' | 'put_volume' | 'gamma', number | null> | null
  top: Partial<Record<'oi' | 'volume' | 'gross_gamma', OptionsTopStrike[]>>
  definitions: OptionsGexDefinitions
  notes: string[]
}

export type CapturedExpiry = {
  expiry_id: number; future: string; expiry: string; trading_class: string; captured_at: string; trading_date: string
  multiplier: number | null; contracts: number; future_price?: number | null
  call_open_interest: number | null; put_open_interest: number | null; call_volume: number | null; put_volume: number | null
  call_open_interest_count: number; put_open_interest_count: number; call_volume_count: number; put_volume_count: number
  put_call_oi_ratio: number | null; put_call_volume_ratio: number | null
  call_volume_oi?: number | null; put_volume_oi?: number | null; call_paired_count?: number; put_paired_count?: number
  atm_iv: number | null; atm_strike: number | null; risk_reversal: number | null
  iv_points: { strike: number; moneyness_pct: number; iv: number }[]
}

export type OptionsScanRow = Pick<OptionsChainRow, 'strike' | 'right' | 'bid' | 'ask' | 'market_data_type' |
  'delta' | 'iv' | 'open_interest' | 'volume' | 'multiplier'> & {
  expiry_id: number; expiry: string; future: string; trading_class: string; captured_at: string; quote_at: string; dte: number
}

export type TradingRv = { value: number | null; status: string; window: number; observations: number; required: number }
export type TradingIvRank = {
  status: string; rank: number | null; percentile: number | null; current: number | null; observations: number; required: number
}
export type OptionsAnalyticsResponses = OptionsGammaResponses & {
  'option-scan': { status: OptionsDataStatus; captured_at?: string; anchor?: string; contracts: OptionsScanRow[] }
  'trading-volatility': { status: 'no_data' } | { status: 'ok'; captured_at: string; history: { date: string; iv: number | null }[]; rank: TradingIvRank }
  'trading-rv': { status: 'no_data' } | { status: 'ok'; captured_at: string; trading_date: string; realized: Record<string, TradingRv> }
  'expiry-overview': { status: 'ok' | 'no_data'; run_id?: number; expiries: CapturedExpiry[] }
  'iv-term-structure': IvTermResponse
  futures: OptionsFuturesResponse
  expiries: OptionsExpiriesResponse
  snapshots: OptionsSnapshotsResponse
  smile: OptionsSmileResponse
  oi: OptionsOiResponse
  volume: OptionsVolumeResponse
  gex: OptionsGexResponse
  chain: OptionsChainResponse
  movers: OptionsMoversResponse
  'strike-history': OptionsStrikeHistoryResponse
  heatmap: OptionsHeatmapResponse
  overview: OptionsOverviewResponse
}
