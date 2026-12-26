// /api/positioning-model (positioning_model/api.py). Changes are in contracts of 1,000 bbl.

export type ModelId = 'ridge' | 'zero' | 'persistence' | 'linear_weekly' | 'linear_momentum' | 'ridge_expanding' | 'boosted'

export interface Scores {
  n: number
  rmse: number
  mae: number
  r2_vs_unchanged: number | null
  directional_accuracy: number | null
  directional_n: number
  correlation: number | null
  bias: number
}

export interface ModelScores extends Scores { id: ModelId; label: string; baseline: boolean }

export interface DieboldMariano { stat: number; p: number; mean_loss_difference: number; n: number }

export interface Columns<F extends string = string> { fields: F[]; rows: Array<Array<string | number | boolean | null>> }

export interface SeriesRow {
  date: string
  reported: boolean
  available: string | null
  net: number | null
  change: number | null
  estimate: number | null
  lo80: number | null
  hi80: number | null
  lo95: number | null
  hi95: number | null
  est_net: number | null
  est_steps: number | null
  est_net_lo80: number | null
  est_net_hi80: number | null
  est_net_lo95: number | null
  est_net_hi95: number | null
  residual: number | null
  linear_weekly: number | null
  linear_momentum: number | null
  boosted: number | null
  weekly_return_pct: number | null
  direction: number | null
  vol_pct: number | null
  spot_sessions: number | null
}

export interface DriverFeature { feature: string; label: string; value: number; standardized_coefficient: number; contribution: number }
export interface DriverGroup { group: string; contribution: number; features: DriverFeature[] }
export interface Drivers { date: string; reported: boolean; intercept: number; lam: number; estimate: number; groups: DriverGroup[] }

export interface MomentumReading {
  horizon: number
  return_pct: number
  z: number
  z_prev: number | null
  direction: -1 | 0 | 1
  direction_prev: -1 | 0 | 1 | null
  sign_change_move_pct: number | null
}

export interface Scenario { weekly_sd: number; move_pct: number; estimated_change: number; direction: number; flipped: number[] }

export interface Nowcast {
  date: string
  /** null when withheld: the price window runs past the last CL futures bar (see PriceFeed). */
  estimate: number | null
  withheld?: boolean
  band80: [number, number] | null
  band95: [number, number] | null
  est_net: number | null
  est_net80: [number, number] | null
  est_steps: number | null
  anchor: string
  spot_sessions: number
  price_session: string
  expected_release: string
}

/** CL futures feed status, computed per request after the result cache (positioning_model/api.py apply_price_feed). */
export interface PriceFeed {
  status: 'ok' | 'degraded'
  cl_last: string | null
  age_days: number | null
  max_age_days: number
  withheld: string[]
  reasons: string[]
}

export interface RegimeRow {
  group: 'move' | 'period' | 'price_basis' | 'trend' | 'volatility'
  bucket: string
  n: number
  rmse_unchanged: number
  ridge: { rmse: number; r2_vs_unchanged: number | null; directional_accuracy: number | null }
  linear_weekly: { rmse: number; r2_vs_unchanged: number | null; directional_accuracy: number | null }
  linear_momentum: { rmse: number; r2_vs_unchanged: number | null; directional_accuracy: number | null }
}

export interface DirectionEvent {
  signal: string
  direction: 'up' | 'down'
  n: number
  mean_actual?: number
  median_actual?: number
  mean_estimated?: number
  share_actual_with_flip?: number
  share_estimated_with_flip?: number
  mean_actual_other_weeks?: number | null
  last?: string
}

export interface CoefficientStability {
  feature: string
  group: string
  latest: number
  median: number
  p10: number
  p90: number
  same_sign_as_latest: number | null
  same_sign_recent: number | null
}

export interface PositioningModel {
  generated_at: string
  model_version: number
  market: string
  barrels_per_contract: number
  primary: 'ridge'
  history_note: string
  labels: Record<ModelId, string>
  config: { horizons: number[]; vol_window: number; vol_short: number; vol_long: number; train_weeks: number; min_train_weeks: number;
    inner_validation_weeks: number; lambdas: number[]; band_residuals: number; bands: number[]; state_window: number }
  features: Array<{ id: string; group: string; label: string }>
  inputs: {
    cot: { dataset: string; first: string; last: string; last_available: string; reports: number; delayed_reports: number; delay_notes: string[] }
    prices: {
      cl_eia: { first: string | null; last: string | null; sessions: number }
      cl_ibkr: { first: string | null; last: string | null; sessions: number; error?: string }
      spot: { first: string | null; last: string | null; sessions: number; gap_sessions: number; tail_sessions: number }
      last_session: string
    }
  }
  reproduction: {
    reference: { value: number; source: string } | null
    start: string; end: string; n: number
    cl_log_return: number | null
    spot_usd_change: number | null
    periods: Array<{ period: string; n: number; correlation: number | null }>
    note: string
  }
  lead_lag: Record<'contemporaneous' | 'position_change_then_next_return' | 'return_then_next_position_change', { n: number; correlation: number | null }>
  evaluation: {
    start: string; end: string; weeks: number
    models: ModelScores[]
    diebold_mariano: Partial<Record<ModelId, DieboldMariano | null>>
    coverage: Record<string, { nominal: number; observed: number | null; n: number }>
    multiweek: Array<Scores & { weeks: number }>
  }
  stability: {
    path: Columns
    features: CoefficientStability[]
    lambda_counts: Record<string, number>
    refits: number
    rolling_r2: Array<{ date: string; ridge: number | null; linear_weekly: number | null; linear_momentum: number | null }>
  }
  regimes: { rows: RegimeRow[]; vol_cuts_annualized_pct: { vol_low_max: number | null; vol_high_min: number | null } }
  events: DirectionEvent[]
  latest: {
    date: string; reported: boolean; price_session: string; vol_pct: number; direction: number; strength: number; weekly_sd_pct: number
    momentum: MomentumReading[]
    scenarios: Scenario[]
    withheld?: boolean
  }
  drivers: Drivers[]
  nowcast: Nowcast[]
  series: Columns<keyof SeriesRow>
  warnings: string[]
  caveats: string[]
  /** Optional only for a payload from a server older than the feed check; treat absence as unknown, not ok. */
  price_feed?: PriceFeed
}
