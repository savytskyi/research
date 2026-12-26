import type { ClOptionsResult } from '../../pages/ClOptionsResults'

export type Stats = { n: number; mean: number | null; median: number | null; win: number | null }
export type Coverage = { first: string | null; last: string | null; observed: number; expected: number; non_positive_prices?: number; availability_required?: boolean; unverified_contract_sessions?: number; missing_roll_close_sessions?: number; unsupported_contract_schedule?: boolean }
export type Point = { date: string; value: number | null }
type Observation = { signal: string; entry: string; exit: string; result: number; value?: number; score?: number }
type Pair = { date: string; x: number; y: number }
export type Interval = [number, number] | null
type Effect = { mean_difference: number | null; ci95: Interval; p: number | null; lag_sessions: number }
type Conditional = {
  summary: Stats;
  baseline: Stats;
  nonmatched?: Stats;
  nonoverlap: number;
  matched: number;
  overlap?: { eligible: number; matched: number; nonmatched: number };
  effect?: Effect & { standardized_mean_difference: number | null };
  rows: Observation[];
}
export type Benchmark = {
  name: string; start: string; end: string; status: string;
  cumulative: number | null; excess: number | null; drawdown: number | null; curve: Point[];
}
type Strategy = {
  summary: Stats;
  cumulative: number | null;
  drawdown: number | null;
  status: string;
  curve: Point[];
  rows: Observation[];
  benchmark?: Benchmark | null;
}
export type Family = {
  scope: 'exploratory' | 'holdout';
  method: 'holm';
  comparisons: Array<{
    horizon: number; n: number; nonoverlap: number; mean_difference: number | null;
    ci95: Interval; p: number | null; adjusted_p: number | null;
  }>;
}
export type Validation = {
  mode: 'fixed' | 'walk_forward';
  development: { start: string; end: string; result: Conditional | Strategy };
  holdout: { start: string; end: string; result: Conditional | Strategy };
  walk_forward?: {
    n: number; nonoverlap: number; model_rmse: number | null; baseline_rmse: number | null;
    model_mae: number | null; baseline_mae: number | null; mse_skill: number | null; loss_effect?: Effect | null;
    minimum_training_per_group?: number;
    rows?: Array<{ signal: string; entry: string; exit: string; train_end: string; train_n: number; actual: number; prediction: number; baseline: number }>;
  };
}
type AnalogRelease = { date: string; period: string; value: number; actual: number; basis: string }
export type ReleaseAnalogs = {
  comparison?: undefined;
  study: 'analogs';
  target: AnalogRelease | null;
  rows: Array<AnalogRelease & {
    distance: number; difference: number; entry: string; exit: string; result: number; episode: number;
  }>;
  metric: { label: string; unit: string };
  summary: Stats;
  candidates: number;
  overlap: { windows: number; episodes: number; nonoverlap: number };
  outcome_cutoff: string | null;
}
type FeatureObservation = { period: string; available: string; value: number; percentile: number; basis: string; history: number }
type MarketState = { date: string; period: string; features: Record<string, FeatureObservation> }
export type MarketAnalogs = Pick<ReleaseAnalogs, 'study' | 'summary' | 'candidates' | 'overlap' | 'outcome_cutoff'> & {
  comparison: 'market';
  target: MarketState | null;
  target_date: string | null;
  latest_release: string | null;
  features: Array<{ key: string; label: string; unit: string }>;
  target_feature_gaps?: Record<string, string>;
  target_release_missing?: boolean;
  feature_coverage: Record<string, { available: number; normalized: number; first: string | null; last: string | null }>;
  min_history: number;
  release_count: number;
  comparable_count: number;
  eligible_nonoverlap: number;
  distribution: number[];
  rows: Array<MarketState & {
    similarity: number; differences: Record<string, { raw: number; percentile: number }>;
    entry: string; exit: string; result: number; episode: number; path: Array<number | null>;
  }>;
}
type PriceProvenance = { mode: 'strict' | 'retrospective'; price_cutoff?: string }
export type Result = { coverage: Coverage; validation?: Validation; family?: Family } & (
  ({ study: 'conditional' } & Conditional & SignalCoverage) |
  ({ study: 'strategy' } & Strategy & SignalCoverage) |
  { study: 'cross'; provenance?: PriceProvenance; other_coverage: Coverage; n: number; expected: number; r: number | null; slope: number | null; pairs: Pair[];
    fit: Array<{ x: number; y: number }>; rolling: Point[]; lead: Array<{ lag: number; r: number | null; n: number }> } |
  {
    study: 'events';
    provenance?: PriceProvenance;
    releases: number;
    horizons: Array<Stats & { horizon: number }>;
    rows: Array<{ date: string; basis: string; values: Record<string, number | null> }>;
  } |
  ReleaseAnalogs | MarketAnalogs
) | ClOptionsResult
export type SignalCoverage = {
  candidates: number; signal_first: string | null; signal_last: string | null; signal_count: number;
  provenance?: { mode: 'strict' | 'reconstructed'; archive_editions?: number; eligible?: number; excluded?: number; later_vintage?: number; pricing?: string; excluded_periods?: Record<string, string> }
}
