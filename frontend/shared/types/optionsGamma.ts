// Responses of /api/options/gamma-* (options/gamma_api.py over options/analytics; see docs/options-api.md -> Gamma / GEX).
// Every signed figure carries `scenario` (positioning inferred, not observed); every response carries `quality`.

type Num = number | null
type Status = 'ok' | 'no_data'

export type GammaScenario = {
  id: string; name: string; label: string; description: string; basis: string; hypothetical: true
  positioning: 'inferred_not_observed'; positioning_observed: false; note: string
}
export type GammaScenarioId = 'calls_positive_puts_negative' | 'dealers_short_all' | 'dealers_long_all'

export type GammaCoverage = {
  contracts: number; with_oi: Num; with_gamma: Num; with_exposure: Num
  oi_coverage: Num; gamma_coverage: Num; exposure_coverage: Num; complete: boolean
}
export type GammaSnapshot = {
  run_id: number; trading_date: string; captured_at: string; first_captured_at: string; run_status: string
  full_chain: boolean; filters: Record<string, unknown>
}
export type GammaContractRef = { contract: string; future_con_id: number; contract_rank: number | null; rank_label: string; label: string }
export type GammaExpiryRef = { contract: string; option_expiry: string; trading_class: string; expiry_kind: string | null }
/** an expiry the snapshot should hold (catalogued, not expired) but has no data for: all-expiry totals exclude it */
export type GammaMissingExpiry = GammaExpiryRef & { option_contracts: number }
export type GammaQuality = {
  snapshot_timestamp: string | null; snapshot: GammaSnapshot | null; coverage: GammaCoverage | null; complete: boolean
  contracts_included: string[]; missing_contracts: GammaContractRef[]; expiries_included: GammaExpiryRef[]
  missing_expiries: GammaMissingExpiry[]; warnings: string[]
  /** Gaps that change the numbers (stale snapshot, expired / missing expiries, missing contracts): shown unfolded. */
  alerts?: string[]; freshness?: GammaFreshness
}
export type GammaFreshness = {
  as_of: string; current_trading_date: string; snapshot_trading_date: string; age_hours: number
  sessions_behind: number; stale: boolean; expired_expiries: { contract: string; option_expiry: string; trading_class: string }[]
}
export type GammaSeriesQuality = {
  points: number; incomplete_points: number; complete: boolean; first_snapshot: string | null; last_snapshot: string | null
  contracts_included: string[]; warnings: string[]
}
export type GammaFuture = GammaContractRef & { future_expiry: string; contract_rank_label: string }
export type GammaOptionExpiry = { selection: 'all' | 'one'; expiry: string | null; trading_class: string | null; expiry_kind: string | null }
export type GammaWall = { strike: number; value: number; share: Num; share_of_total_gross: Num; distance: Num; distance_pct: Num; neighbourhood_share: Num }
export type GammaCrossing = {
  x: number; price: number; distance: number; distance_pct: number; shift: Num; interpolated_x: number; bracket: [number, number]
  direction: 'negative_to_positive' | 'positive_to_negative'; method: 'bisection' | 'linear' | 'grid_zero'
}
type Requested = { future: string | null; rank: number | null; expiry: string }
type Base = { symbol: string; status: Status; reason: string | null }
type Sided<F extends string> = { [K in F | `call_${F}` | `put_${F}`]: Num }

export type GammaStrikeRow = {
  strike: number; moneyness: Num; moneyness_pct: Num; contracts: number; with_exposure: number; complete: boolean
  /** raw IBKR gamma of the option (one expiry only; null when all expiries are summed) */
  call_gamma: Num; put_gamma: Num; call_gamma_source: string | null; put_gamma_source: string | null
  signed_gex_proxy: Num; delta_notional: Num
} & Sided<'open_interest' | 'gamma_oi' | 'gross_gamma_exposure' | 'delta_oi'>
export type GammaStrikesResponse = Base & {
  requested: Requested; future: GammaFuture | null; option_expiry: GammaOptionExpiry; future_price: Num; multiplier?: Num
  totals: Record<string, Num> | null; scenario: GammaScenario; quality: GammaQuality; strikes: GammaStrikeRow[]
  units: Record<string, string>; definitions: Record<string, string>
}

type CompareField = 'open_interest' | 'gamma_oi' | 'gross_gamma_exposure' | 'call_gross_gamma_exposure' | 'put_gross_gamma_exposure' | 'signed_gex_proxy' | 'delta_oi'
export type OptionComparisonCoverage = { compared: number; excluded: Record<string, number> }
export type GammaChange = {
  current: Num; base: Num; change: Num; pct: Num; flag: string | null
  comparable_current?: Num; comparable_base?: Num; coverage?: OptionComparisonCoverage
}
export type GammaCompareSeries = {
  key: string; label: string; status: Status; requested_date: string | null; requested_at: string | null; reason: string | null
  snapshot: GammaSnapshot | null; actual_date: string | null; contract: string; contract_rank: number | null
  option_expiry: GammaOptionExpiry; future_price: Num; coverage: GammaCoverage | null
  points: ({ strike: number; moneyness_pct?: Num } & Record<CompareField, Num>)[]
  changes?: ({ strike: number; presence: 'both' | 'current_only' | 'base_only'; comparison_coverage?: Record<CompareField, OptionComparisonCoverage> } & { [K in `${CompareField}_change`]: Num })[]
  summary_changes?: Record<CompareField | 'future_price', GammaChange> | null
}
export type GammaCompareResponse = Base & {
  requested: Requested; fields: CompareField[]; future?: GammaFuture; option_expiry: GammaOptionExpiry
  series: GammaCompareSeries[]; scenario: GammaScenario; quality: GammaQuality
}

type ContractMeasure = 'gross_gamma_exposure' | 'call_gross_gamma_exposure' | 'put_gross_gamma_exposure' | 'signed_gex_proxy' | 'gamma_oi' | 'delta_oi' | 'delta_notional'
export type GammaContractRow = GammaFuture & Record<ContractMeasure, Num> & {
  status: Status; reason: string | null; future_price: Num; open_interest: Num; futures_open_interest: Num; share_of_total_gross: Num
  largest_gross_gamma_strike: Num; call_wall: GammaWall | null; put_wall: GammaWall | null; gross_wall: GammaWall | null
  gamma_flip_proxy: Num; distance_to_gamma_flip: Num; distance_to_gamma_flip_pct: Num; gamma_flip_crossings: number[]
  gamma_flip_status: string | null; signed_gex_ratio: Num; gamma_regime: 'positive_proxy' | 'near_zero' | 'negative_proxy' | null
  option_expiries: { expiry_id: number; option_expiry: string; trading_class: string; expiry_kind: string | null }[]
  coverage: GammaCoverage | null
}
export type GammaContractsResponse = Base & {
  total: (Record<ContractMeasure | 'open_interest', Num> & { coverage: GammaCoverage | null }) | null
  contracts: GammaContractRow[]; scenario: GammaScenario; quality: GammaQuality
  units: Record<string, string>; definitions: Record<string, string>
}

type ContributionMeasure = 'gross_gamma_exposure' | 'signed_gex_proxy' | 'call_gross_gamma_exposure' | 'put_gross_gamma_exposure' | 'delta_oi' | 'delta_notional'
/** share_of_total = value / total (fraction; can leave [0, 1] for signed totals); share_of_absolute = |value| / sum |values| */
export type GammaShare = { value: Num; share_of_total: Num; share_of_absolute: Num }
type Others = Record<ContributionMeasure, GammaShare & { count: number }> | null
export type GammaContributionsResponse = Base & {
  measures: ContributionMeasure[];
  totals: Record<ContributionMeasure, Num> | null;
  others: Others
  contracts: (Omit<GammaContractRef, 'future_con_id'> & {
    future_con_id: number;
    contract_rank_label: string;
    coverage: GammaCoverage | null;
    measures: Record<ContributionMeasure, GammaShare>
  })[]
  scenario: GammaScenario;
  quality: GammaQuality;
  units: Record<string, string>
}
export type GammaExpiryContributionsResponse = Base & {
  requested: { future: string | null; rank: number | null };
  future: GammaContractRef | null
  measures: ContributionMeasure[];
  totals: Record<ContributionMeasure, Num> | null;
  others: Others
  expiries: {
    expiry_id: number;
    option_expiry: string;
    trading_class: string;
    expiry_kind: string | null;
    label: string;
    coverage: GammaCoverage | null;
    measures: Record<ContributionMeasure, GammaShare>
  }[]
  scenario: GammaScenario;
  quality: GammaQuality;
  units: Record<string, string>
}

type TermMeasure = 'gross_gamma_exposure' | 'signed_gex_proxy' | 'call_gross_gamma_exposure' | 'put_gross_gamma_exposure' | 'delta_oi' | 'delta_notional' | 'open_interest'
export type GammaTermRow = Record<TermMeasure, Num> & {
  contract_rank: number; rank_label: string; contract_rank_label: string; contract: string; label: string; status: Status; reason: string | null
  future_con_id: number | null; future_expiry: string | null; future_price: Num; share_of_total_gross: Num; cumulative_share_of_total_gross: Num
  signed_gex_ratio: Num; gamma_regime: string | null; normalized: Record<string, Num> | null
  option_expiries: { expiry_id: number; option_expiry: string; trading_class: string }[] | null; coverage: GammaCoverage | null
  gamma_flip_proxy: Num; distance_to_gamma_flip: Num; distance_to_gamma_flip_pct: Num
}
export type GammaTermResponse = Base & {
  depth: number; measures: TermMeasure[]; total: (Record<TermMeasure, Num> & { coverage: GammaCoverage | null }) | null
  rows: GammaTermRow[]; omitted_contracts?: string[]; scenario: GammaScenario; quality: GammaQuality; units: Record<string, string>
}

export type GammaProfilePoint = {
  price: number; shift: number; gross_gamma_exposure: number; call_gross_gamma_exposure: number; put_gross_gamma_exposure: number
  /** under `scenario`: call_contribution = w_C x call gross, put_contribution = w_P x put gross, signed_gex = their sum */
  call_contribution: number; put_contribution: number; signed_gex: number
}
export type GammaProfileResponse = Base & {
  requested: Requested;
  future: GammaFuture | null;
  option_expiry: GammaOptionExpiry;
  future_price: Num
  axis?: 'price';
  grid?: { mode: 'pct' | 'abs'; range: number; step: number; unit: 'percent' | 'price' };
  label?: string
  iv_model?: { name: string; label: string; description: string };
  pricing_model?: string
  option_expiry_cutoff?: string
  rate?: { rate: number; source: string; as_of: string | null; fallback: boolean }
  points: GammaProfilePoint[];
  at_current?: Omit<GammaProfilePoint, 'shift'>
  zero_crossings: GammaCrossing[];
  nearest_zero_crossing: GammaCrossing | null
  gross_gamma_max: { x: number; price: number; value: number; distance: number; shift: number; at_grid_edge: boolean } | null
  gross_gamma_zones?: { low: number; high: number; peak: number; peak_value: number; at_grid_edge: boolean }[]
  model_check?: { model_to_observed_gross: Num; observed_at_current: { gross_gamma_exposure: Num; signed_gex_proxy: Num } }
  profile_coverage?: {
    rows: number;
    used: number;
    excluded_rows: number;
    used_share_of_observed_gross: Num;
    excluded: Record<string, {
      rows: number;
      observed_gross: Num
    }>
  }
  scenario: GammaScenario;
  quality: GammaQuality;
  units: Record<string, string>;
  definitions: Record<string, string>
}

type Roll = { snapshot_run_id: number; trading_date: string; old_contract: string; new_contract: string; old_future_con_id: number; new_future_con_id: number }
type HistoryBase = Base & {
  view: 'contract' | 'rank'; future: string | null; rank: number | null; rank_label: string | null
  range: { start: string | null; end: string | null }; granularity: 'daily' | 'snapshot'
  /** rank view: one marker per contract change; values are never differenced across a roll */
  roll_markers: Roll[]; scenario: GammaScenario; quality: GammaSeriesQuality; units: Record<string, string>; definitions: Record<string, string>
}
type PointBase = {
  snapshot_run_id: number; trading_date: string; captured_at: string; contract: string; contract_rank: number | null; future_price: Num
  roll_event: boolean; old_contract?: string; new_contract?: string; coverage: GammaCoverage | null; missing_expiries: GammaMissingExpiry[]
  gamma_flip_proxy: Num; distance_to_gamma_flip: Num; distance_to_gamma_flip_pct: Num; signed_gex_ratio: Num; gamma_regime: string | null
}
export type GammaFlipPoint = PointBase & {
  gamma_flip_crossings: number[]; signed_gex_at_current: Num; signed_gex_at_current_model: Num; profile_status: string
  gamma_flip_change: { change: Num; flag: string | null }
}
export type GammaFlipHistoryResponse = HistoryBase & { axis: 'price' | 'shift' | 'shift_pct'; points: GammaFlipPoint[] }
export type GammaSeriesPoint = PointBase & Record<ContractMeasure | 'open_interest' | 'largest_gross_gamma_strike', Num> & {
  future_con_id: number; contract_rank_label: string | null
  call_wall: GammaWall | null; put_wall: GammaWall | null; gross_wall: GammaWall | null
  rank_change?: { from_rank: number | null; to_rank: number | null }
  change_from_previous: Record<string, { change: Num; flag: string | null; moved?: boolean | null }>
}
export type GammaSeriesResponse = HistoryBase & { points: GammaSeriesPoint[] }

export type GammaHeatmapMetric = 'gross_gamma_exposure' | 'signed_gex_proxy' | 'call_gross_gamma_exposure' | 'put_gross_gamma_exposure'
  | 'gamma_oi' | 'call_gamma_oi' | 'put_gamma_oi' | 'open_interest' | 'delta_oi'
  | 'gross_gamma_exposure_change' | 'signed_gex_proxy_change' | 'gamma_oi_change'
export type GammaHeatmapResponse = Base & {
  future: string;
  option_expiry: GammaOptionExpiry;
  metric: GammaHeatmapMetric;
  granularity: 'daily' | 'snapshot'
  range: { start: string; end: string | null };
  unit: string;
  change: boolean
  dates: string[];
  strikes: number[]
  /** values[strikeIndex][dateIndex]; null = strike absent from that snapshot (never 0) */
  values: Num[][];
  value_range: { min: number; max: number } | null
  columns: {
    run_id: number;
    trading_date: string;
    captured_at: string;
    future_price: Num;
    previous_run_id: number | null;
    contract: string;
    coverage: GammaCoverage | null;
    missing_expiries: GammaMissingExpiry[]
  }[]
  scenario: GammaScenario | null;
  quality: GammaSeriesQuality
}

export type GammaWalls = {
  future_price: Num; call_wall: GammaWall | null; put_wall: GammaWall | null; gross_wall: GammaWall | null; largest_gross_gamma_strike: Num
  top_strikes: { rank: number; strike: number; value: number; share: Num; distance_pct: Num }[] | null; top_strikes_share: Num
  coverage: GammaCoverage | null
}
type WallEntry = GammaWalls & {
  key: string; label: string; status: Status; requested_date: string | null; requested_at: string | null; reason: string | null
  snapshot: GammaSnapshot | null; actual_date: string | null; contract: string; contract_rank: number | null
}
export type GammaWallsResponse = Base & {
  requested: Requested; top: number; future?: GammaFuture; option_expiry?: GammaOptionExpiry
  current: WallEntry | null
  comparisons: (WallEntry & { moves: Record<'call_wall' | 'put_wall' | 'largest_gross_gamma_strike', GammaChange> | null })[]
  quality: GammaQuality; units: Record<string, string>; definitions: Record<string, string>
}

// gamma-oi-changes: daily option OI changes of one actual future, matched contract by contract (IBKR conId).
export type OiGammaUnit = 'usd_1pct' | 'futures_1usd'
export type OiChangeStatus = 'matched' | 'no_base' | 'expiry_not_in_base' | 'expired' | 'not_observed' | 'not_in_current'
  | 'oi_missing' | 'source_mismatch'
export type OiChangeRow = {
  option_con_id: number; local_symbol: string; option_expiry: string; trading_class: string; expiry_kind: string | null
  strike: number; right: 'C' | 'P'; dte: number; oi_base: Num; oi_current: Num; oi_change: Num; oi_change_pct: Num
  flag: string | null; status: OiChangeStatus
  /** Current session's cumulative volume at the current capture (intraday) / at the base capture. */
  volume_current: Num; volume_base: Num; rank?: number
  /** Raw IBKR gamma per option and the option's own underlying futures price in each snapshot. */
  gamma_base: Num; gamma_current: Num; future_price_base: Num; future_price_current: Num
  /** Gross gamma exposure in the requested unit; the change = OI-driven + repricing. Null unless gamma_status is ok. */
  gamma_status: OiGammaStatus | null
  gex_base: Num; gex_current: Num; gex_change: Num; gex_change_oi: Num; gex_change_reprice: Num
}
export type OiGammaStatus = 'ok' | 'gamma_missing' | 'gamma_source_mismatch' | 'spec_mismatch' | 'price_missing' | 'spec_missing'
type GexParts<P extends string> = Record<`${P}_gex_base` | `${P}_gex_current` | `${P}_gex_change` | `${P}_gex_change_oi` | `${P}_gex_change_reprice`, number>
export type OiChangeTotals = {
  matched: number; call_matched: number; put_matched: number; oi_current: number; oi_base: number
  call_added: number; call_removed: number; call_net: number; put_added: number; put_removed: number; put_net: number
  added: number; removed: number; net: number; expired_contracts: number; expired_oi: number
  no_base_contracts: number; no_base_oi: number; not_in_current_contracts: number
  excluded_oi_missing: number; excluded_source_mismatch: number
  gamma_compared: number; call_gamma_compared: number; put_gamma_compared: number; gamma_excluded: Partial<Record<OiGammaStatus, number>>; expired_gex: number; no_base_gex: number
} & GexParts<'call' | 'put' | 'gross' | 'signed'>
export type OiChangeExpiry = OiChangeTotals & {
  option_expiry: string; trading_class: string; expiry_kind: string | null; dte: number
  state: 'live' | 'expired' | 'not_in_current' | 'no_base'; contracts: number
}
export type OiChangeStrike = {
  strike: number; call_contracts: number; put_contracts: number
  call_net: Num; put_net: Num; call_added: Num; call_removed: Num; put_added: Num; put_removed: Num
  call_gamma_contracts: number; put_gamma_contracts: number
} & { [K in keyof GexParts<'call' | 'put' | 'signed'>]: Num }
export type GammaOiChangesResponse = Omit<Base, 'status'> & {
  status: Status | 'incompatible'
  requested: { future: string; expiry: string; side: 'all' | 'calls' | 'puts'; compare: string; limit: number; unit: OiGammaUnit; sort: 'gamma' | 'oi' }
  future: { contract: string; future_con_id: number; multiplier: Num }; option_expiry: GammaOptionExpiry
  positioning: string; positioning_note: string
  current?: GammaSnapshot | null
  comparison: {
    key: string; label: string; status: string; requested_date: string | null; requested_at: string | null; reason: string | null
    snapshot: GammaSnapshot | null; actual_date: string | null; sessions_spanned: number | null
  } | null
  compatibility: {
    compatible: boolean; reason: string | null; identity: string; same_trading_date: boolean; sessions_spanned: number | null
    current_oi_trading_date: string | null; base_oi_trading_date: string | null
  } | null
  totals: OiChangeTotals | null; increases: OiChangeRow[]; decreases: OiChangeRow[]; strikes: OiChangeStrike[]; expiries: OiChangeExpiry[]
  source: { provider: string; exchange: string; publication: string; volume: string }
  definitions: Record<string, string>; units: Record<string, string>; quality: GammaQuality
}

// gamma-oi-coverage: per trading date, expected vs captured option contracts with OI (latest run of the date).
export type OiCoverageExpiry = {
  option_expiry: string; trading_class: string; expiry_kind: string | null; dte: number
  state: 'collected' | 'not_collected'; expected: number; requested: number; captured: number; missing: number; coverage: Num
}
export type OiCoverageDay = {
  /** CME holiday name (pricing/cme_calendar.py) when the trading date is one; its OI session is null without a snapshot. */
  trading_date: string; holiday: string | null; oi_trading_date: string | null; run_id: number | null; captured_at: string | null; full_chain: boolean | null
  state: 'complete' | 'partial' | 'no_snapshot' | 'holiday'; expected_expiries: number | null; collected_expiries: number
  expected: Num; requested: number; captured: number; missing: Num; coverage: Num; expiries: OiCoverageExpiry[]
}
export type GammaOiCoverageResponse = {
  symbol: string; status: Status; reason: string | null
  requested: { future: string; days: number; as_of: string }
  future: { contract: string; future_con_id: number }
  source: { provider: string; exchange: string; publication: string; volume: string }
  definitions: Record<string, string>; days: OiCoverageDay[]
}

// gamma-dealer-scenarios: hypothetical dealer gamma A / B of one future and the futures hedge change for +/- move.
export type DealerScenarioId = 'A' | 'B'
export type DealerHedge = {
  move: number; dealer_delta_change: number; hedge_futures: number; hedge_barrels: Num
  action: 'buy' | 'sell' | 'none'; with_move: boolean | null
}
export type DealerScenarioStrike = { strike: number; distance_pct: Num; dealer_gamma_futures: Num; dealer_gex: Num; call_dealer_gex: Num; put_dealer_gex: Num }
export type DeltaSensitivityValues = {
  vanna: number; charm: number
  iv_delta_change: number; time_delta_change: number; combined_delta_change: number; interaction_delta_change: number
  hedge_futures: number
}
export type DealerDeltaSensitivity = {
  total: DeltaSensitivityValues
  strikes: (DeltaSensitivityValues & { strike: number })[]
  expiries: (DeltaSensitivityValues & { option_expiry: string; trading_class: string; expiry_id: number })[]
}
export type DeltaSensitivityCoverage = {
  iv_shift: number; elapsed_days: number; discounting: string
  expiry_cutoff: { time: string; timezone: string }
  rows_used: number; known_oi: number; total_known_oi: Num
  rows_reaching_expiry: number; rows_iv_floored: number
  excluded: Record<string, { rows: number; observed_gross: Num }>
}
export type ChainAnalyticsResult = {
  reason: string | null
  implied_move: Num
  straddle_move: { move: number; strike: number; distance_pct: number; flags: string[] } | null
  expiry_at?: string; last_trade_at?: string; expiration_date?: string; reference_price?: number; price_unit?: string; feed?: string | null
  exercise_style?: string; iv_source?: string; model?: string; hedge_unit?: string; multiplier?: number; listed?: number
  delta_sensitivity: DeltaSensitivityCoverage | null
  scenarios?: Partial<Record<DealerScenarioId, DealerDeltaSensitivity>>
  excluded?: DeltaSensitivityCoverage['excluded']
  rate?: GammaDealerScenariosResponse['rate']
}
export type DealerScenarioResult = {
  id: DealerScenarioId; name: string; label: string; description: string; call_weight: number; put_weight: number; hypothetical: true
  net_gamma_futures: Num; net_gamma_barrels: Num; call_gamma_futures: Num; put_gamma_futures: Num; net_dealer_gex: Num; net_to_gross: Num
  regime: 'stabilizing' | 'destabilizing' | 'near_neutral' | null
  hedges: { local: DealerHedge | null; static_iv: DealerHedge | null }[]
  strikes: DealerScenarioStrike[]
  delta_sensitivity?: DealerDeltaSensitivity
}
export type GammaDealerScenariosResponse = Base & {
  requested: Requested & { move: number; iv_shift?: number; elapsed_days?: number }; hypothetical: true; positioning: 'inferred_not_observed'; positioning_observed: false; note: string
  reference: { scenario: GammaScenario; equals_scenario: DealerScenarioId; signed_gex_proxy?: Num; gross_gamma_exposure?: Num }
  future: GammaFuture | null; option_expiry: GammaOptionExpiry; future_price: Num
  futures_multiplier?: Num; futures_multiplier_source?: 'futures_contract' | 'option_multiplier' | null; option_multipliers?: number[]
  moves?: number[]; neutral_ratio?: number; pricing_model?: string; iv_model?: string
  rate?: { rate: number; source: string; fallback: boolean }; method_version?: string
  gross_gamma_futures?: Num; gross_gamma_exposure?: Num; call_gamma_futures?: Num; put_gamma_futures?: Num
  short_dated_gamma_share?: Num; static_iv?: { rows_used: number; excluded: Record<string, { rows: number; observed_gross: Num }> } | null
  delta_sensitivity?: DeltaSensitivityCoverage | null
  scenarios: DealerScenarioResult[]
  units: Record<string, string>; definitions: Record<string, string>; quality: GammaQuality
}

// gamma-snapshot-heatmap: multi-day snapshot time x strike gamma / OI of one future or the rolling front (options/analytics/gamma_snapshot_heatmap.py).
export type GammaSnapshotHeatmapUnit = 'usd_1pct' | 'futures_1usd'
export type GammaSnapshotHeatmapLevel = { strike: number; value: number; distance: Num; distance_pct: Num }
export type GammaSnapshotHeatmapChange = {
  oi: Num; repricing: Num; total: Num; identity_error: Num
  observed: { current: Num; base: Num }
  coverage: { compared: number; excluded: Record<string, { contracts: number; current: Num; base: Num }> }
}
export type GammaSnapshotHeatmapColumn = {
  run_id: number;
  trading_date: string;
  started_at: string;
  finished_at: string | null
  first_captured_at: string;
  last_captured_at: string
  contract: string;
  future_con_id: number;
  contract_rank: number | null;
  future_price: Num;
  roll: boolean
  /** exchange OI session the snapshot carries (published once per session) */
  oi_trading_date: string
  /** false: same OI session as the previous snapshot of this future, so no new positioning */
  oi_new: boolean
  oi_comparison_coverage?: OptionComparisonCoverage | null
  oi_base: { run_id: number; oi_trading_date: string; captured_at: string } | null
  no_base_oi: Num
  previous: { run_id: number; captured_at: string } | null
  coverage: Omit<GammaCoverage, 'complete'>
  gamma_sources: string[]
  totals: { call: Num; put: Num; gross: Num; signed_proxy: Num; call_oi: Num; put_oi: Num }
  distance_bands: { low_pct: number; high_pct: number | null; value: Num; share: Num }[]
  levels: {
    largest_call_oi: GammaSnapshotHeatmapLevel | null;
    largest_put_oi: GammaSnapshotHeatmapLevel | null;
    largest_gross: GammaSnapshotHeatmapLevel | null
  }
  change: GammaSnapshotHeatmapChange | null
  implied_move: { expiry_id: number; atm_iv: number; days_to_expiry: number; move: number; upper: number; lower: number } | null
  implied_move_expiry: { option_expiry: string; trading_class: string } | null
  /** the future's own quotes captured during the run: [UTC ISO, price] */
  quotes: [string, number][]
}
/** State of a scheduled snapshot slot (options/slot_status.py); never failed/missed while the window is open */
export type SlotStatus = 'upcoming' | 'open' | 'running' | 'completed' | 'failed' | 'missed'
export type SlotAttempt = { run_id: number | null; started_at: string | null; status: string | null; error: string | null
  trigger?: string | null; kind: 'tws' | 'lines_busy' | 'collection' }
export type ScheduledSlot = {
  name: string; start: string; end: string
  /** absent from an older API: derived from the clock and the columns */
  status?: SlotStatus
  run_id?: number | null; trigger?: string | null; started_at?: string | null; finished_at?: string | null
  start_delay_seconds?: number; contracts?: number | null; complete?: number | null; partial?: number | null
  oi_coverage?: number | null; attempts?: SlotAttempt[]
}
export type GammaSnapshotHeatmapSession = {
  trading_date: string; session: boolean; holiday: string | null; columns: number[]
  expected_windows: ScheduledSlot[]
  /** full-Globex-session high / low / last of the session's futures contract (IBKR daily bar); null when not collected */
  price_range?: { high: Num; low: Num; close: Num; contract: string; source: string } | null
}
export type GammaSnapshotHeatmapLayer = 'call' | 'put' | 'call_oi' | 'put_oi' | 'call_oi_change' | 'put_oi_change' | 'gross_change' | 'expiries'
export type GammaSnapshotHeatmapResponse = {
  symbol: string; status: Status; reason: string | null; mode: 'front' | 'contract'; future: string
  option_expiry: GammaOptionExpiry; unit: GammaSnapshotHeatmapUnit; units: Record<string, string>; definitions: Record<string, string>
  method_version: string; days: number; reference_price?: Num
  strike_range?: { min: Num; max: Num; range_pct: number; listed_in_range: number; listed_total: number }
  sessions: GammaSnapshotHeatmapSession[]; columns: GammaSnapshotHeatmapColumn[]; strikes: number[]
  /** layers[name][strikeIndex][columnIndex]; null = not observed (never 0). `expiries` = bit mask over `expiries[].index` */
  layers: Partial<Record<GammaSnapshotHeatmapLayer, Num[][]>>
  expiries: { index: number; expiry_id: number; option_expiry: string; trading_class: string; contract: string }[]
  schedule: { timezone: string; interval_hours: number | null; windows: { name: string; start: string; end: string }[]; since: string | null }
  oi_source: Record<string, string>; scenario: GammaScenario; warnings: string[]
}

// gamma-calendar: today's option book repriced over future calendar dates x hypothetical futures prices
// (options/analytics/gamma_calendar.py). Calls and puts are kept apart; the sign scenario is applied in the browser.
export type GammaCalendarKind = 'all' | 'weekly' | 'monthly'
export type GammaCalendarColumn = {
  index: number; date: string; at: string; anchor: 'snapshot' | 'eval_time'; weekday: string
  session: boolean; weekend: boolean; holiday: string | null
  live_contracts: number; live_oi_share: Num; expiring: number[]; within_1d_share: Num
}
export type GammaCalendarExpiry = {
  index: number; contract: string; future_con_id: number; option_expiry: string; trading_class: string
  kind: string | null; monthly: boolean; cutoff: string; contracts: number; open_interest: number
  gross_at_reference: Num; share_at_reference: Num; in_horizon: boolean
  /** Current gross gamma of this expiry: each future at its reference price, observed OI and observed IV (never the
   * IV scenario); calls + puts, unsigned. captured_at = latest capture among its options. */
  current?: { calls: Num; puts: Num; gross: Num; share: Num; captured_at: string | null }
}
export type GammaCalendarCrossing = { price: number; direction: 'negative_to_positive' | 'positive_to_negative'; method: string }
export type GammaCalendarCell = { column: number; date: string; price: number; value: number }
export type GammaCalendarSides = { calls: Num[][]; puts: Num[][] }
export type GammaCalendarPair = { calls: Num; puts: Num }
export type GammaCalendarLevel = {
  contract: string; strike: number; axis_price: number; open_interest: number; call_open_interest: number
  put_open_interest: number; gross_gamma_exposure: Num
}
export type GammaCalendarScenario = { id: 'A' | 'B'; name: string; label: string; description: string; call_weight: number; put_weight: number }
export type GammaCalendarComparison = {
  matched_contracts: number; current_only: number; previous_only: number; previous_reference_price: Num
  total: GammaCalendarSides; oi_change: GammaCalendarSides; iv_change: GammaCalendarSides; contract_set: GammaCalendarSides
  coverage: { excluded: Record<string, number> }
  headline: Record<'previous' | 'current' | 'comparable_previous' | 'comparable_current' | 'time_decay' | 'price_move' | 'oi_change' | 'iv_change' | 'listed_or_new'
    | 'not_in_current' | 'dealer_model_change' | 'identity_error', GammaCalendarPair>
}
export type GammaCalendarFuture = {
  contract: string; future_con_id: number; contract_rank: number | null; reference_price: number; ratio_to_axis: number
  last_trade_date: string | null; axis: boolean
}
export type GammaCalendarResponse = {
  symbol: string; status: Status; reason: string | null; method_version: string; hypothetical: true
  positioning: string; positioning_observed: false; note: string
  requested: { future: string; kind: GammaCalendarKind; expiry: GammaOptionExpiry; days: number; range_pct: number
    price_min: Num; price_max: Num; step: Num; iv_shift: number; unit: GammaSnapshotHeatmapUnit; compare: boolean }
  scenarios: GammaCalendarScenario[]; units: Record<string, string>; definitions: Record<string, string>; assumptions: string[]
  quality: GammaQuality & { excluded?: Record<string, { rows: number; observed_gross: Num }>; zero_oi_rows?: number }
  snapshot?: { run_id: number; trading_date: string; captured_at: string; first_captured_at: string } | null
  axis?: GammaCalendarFuture; futures?: GammaCalendarFuture[]; futures_expiring?: { contract: string; date: string }[]
  levels?: { open_interest: GammaCalendarLevel[]; gross_gamma: GammaCalendarLevel[] }
  at_reference?: { price: number; calls: Num; puts: Num; gross: Num; signed_a: Num; observed_gross: Num
    observed_rows_with_gamma: number; rows: number; model_to_observed: Num; note: string }
  model?: { pricing: string; iv: string; iv_shift: number; oi: string; rate: number; rate_source: string; rate_fallback: boolean
    discounting: string; move: number; unit: GammaSnapshotHeatmapUnit; eval_time: string; option_expiry_cutoff: string; subsamples: number; day_count: string }
  previous_snapshot?: { run_id: number; trading_date: string; captured_at: string } | null
  comparison?: GammaCalendarComparison | null; comparison_reason?: string | null
  reference_price?: number; rows?: number[]; step?: number; range?: { low: number; high: number }
  columns?: GammaCalendarColumn[]; expiries?: GammaCalendarExpiry[]
  current?: { calls: Num; puts: Num; gross: Num; iv: 'observed'; price: number; note: string }
  /** [column][row], gross per side (never negative); null only when absent */
  calls?: Num[][]; puts?: Num[][]
  /** [column][row] = [expiry index, share, expiry index, share] of the two largest contributors, or null */
  dominant?: (number[] | null)[][]
  reference_line?: { calls: Num; puts: Num; by_expiry: Num[] }[]
  flips?: { crossings: GammaCalendarCrossing[]; nearest: GammaCalendarCrossing | null }[]
  implied_move?: ({ sigma_sqrt_t: number; upper: number; lower: number } | null)[]
  peaks?: { gross?: GammaCalendarCell; gross_date?: GammaCalendarCell; signed_a_min?: GammaCalendarCell | null
    signed_a_max?: GammaCalendarCell | null; reference_date?: GammaCalendarCell }
  expiry_steps?: { expiry: number; date: string; before_column: number; after_column: number; before: Num; after: Num
    change: Num; expiring_contribution: Num; significant: boolean }[]
}

export type OptionsGammaResponses = {
  'gamma-calendar': GammaCalendarResponse
  'gamma-snapshot-heatmap': GammaSnapshotHeatmapResponse
  'gamma-dealer-scenarios': GammaDealerScenariosResponse
  'gamma-oi-changes': GammaOiChangesResponse
  'gamma-oi-coverage': GammaOiCoverageResponse
  'gamma-strikes': GammaStrikesResponse
  'gamma-compare': GammaCompareResponse
  'gamma-contracts': GammaContractsResponse
  'gamma-contributions': GammaContributionsResponse
  'gamma-expiry-contributions': GammaExpiryContributionsResponse
  'gamma-term': GammaTermResponse
  'gamma-profile': GammaProfileResponse
  'gamma-flip-history': GammaFlipHistoryResponse
  'gamma-series': GammaSeriesResponse
  'gamma-heatmap': GammaHeatmapResponse
  'gamma-walls': GammaWallsResponse
}
