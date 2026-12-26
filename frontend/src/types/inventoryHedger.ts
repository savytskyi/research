// Payload of /api/inventory-hedger (python -m inventory_hedger.api study).

export type Outcome = 'cl' | 'sp12' | 'sp13'
export type Regime = 'tight' | 'excess' | 'normalizing' | 'divergent' | 'neutral'
export type Status = 'supported' | 'fragile' | 'not_supported' | 'insufficient'

export interface Span { first: string | null; last: string | null; n?: number }

export interface InSample {
  n: number; n_indep: number; first: string; last: string
  coefs: number[]; t: number[]; p: number | null; p_hac: number | null; p_nonoverlap: number | null
  r2: number | null; ic: number | null; effect: number; feature_sd: number[]; y_mean: number; y_sd: number
  controls?: { n: number; coefs: number[]; p: number | null; controls: string[] }
  eras: Record<string, { n: number; coef: number; t: number }>
  ex_crisis: { n: number; coef: number; p: number | null } | null
  regimes: Partial<Record<Regime, { n: number; coef: number; t: number }>>
  quintiles?: Array<{ n: number; n_indep: number; x_lo: number | null; x_hi: number | null; mean: number | null; se: number | null; hit: number | null }>
}

export interface Oos {
  first: string;
  n: number;
  n_indep: number;
  r2_oos: number;
  cw_t: number | null;
  cw_p: number | null;
  decision_mean: number;
  decision_hit: number | null
}
export interface Sim {
  first: string;
  last: string;
  ann_net: number;
  ann_gross: number;
  sharpe_net: number | null;
  max_dd: number;
  t_net: number | null;
  p_net_one_sided: number | null;
  turnover_per_year: number | null
}

export interface Test {
  id: string; model: string[]; outcome: Outcome; h: number
  insample: InSample | null; oos?: Oos; simulation_reason?: string; sim?: { base: Sim | null; stress: Sim | null }
  q_insample: number | null; q_oos: number | null
  checks: Record<string, boolean>; status: Status
}

export interface StorageBin {
  lo: number;
  hi: number;
  x_mean: number;
  n: number;
  mean: number;
  median: number;
  p25: number;
  p75: number;
  backwardation_share: number
}
export interface StorageFit {
  n: number;
  first: string;
  spearman: number | null;
  slope: number | null;
  t: number | null;
  r2: number | null;
  bins: StorageBin[];
  eras: Record<string, {
    n: number;
    spearman: number | null;
    slope: number | null;
    t: number | null
  }>
}

export interface LeadWindow { n: number; corr: number | null; slope: number | null; t: number | null; p: number | null }
export interface LeadLag {
  windows: Partial<Record<'week' | 'pre' | 'rel' | 'post', LeadWindow>>
  cross: Array<{ lag: number; n: number; corr: number | null; se: number | null }>
  granger: {
    n?: number;
    spread_to_inventory?: {
      coef: number;
      t: number;
      p: number | null
    };
    inventory_to_spread?: {
      coef: number;
      t: number;
      p: number | null
    }
  }
  eras: Record<string, { n: number; corr_week: number | null; corr_release: number | null }>
}

export interface RegimeCell {
  n: number;
  n_indep?: number;
  mean?: number;
  median?: number;
  se?: number | null;
  hit?: number;
  diff_vs_all?: number;
  p_vs_rest?: number | null;
  q?: number | null
}
export interface RegimeStudy {
  counts: Record<Regime, number>
  spells: Record<Regime, { episodes: number; median_weeks: number | null; longest: number | null }>
  outcomes: Record<Outcome, Record<string, { all_mean: number | null; n_all: number; regimes: Record<Regime, RegimeCell> }>>
  comparisons: number; first: string | null
}

export interface Attribution {
  changes: Record<string, {
    n: number;
    first: string;
    last: string;
    r2_price: number;
    r2_physical: number;
    r2_full: number;
    physical_p: number;
    coefs: Record<string, {
      coef: number;
      t: number
    }>
  }>
  levels: Record<string, { n: number; first: string; r2: number; coefs: Record<string, { coef: number; t: number }> }>
}

export interface Current {
  date: string; crude_week: string | null; cush_week: string | null; cot_date: string | null
  regime: Regime | null; regime_cushing: Regime | null; crude_pct_10y: number | null
  crude_sa: number | null; cush_sa: number | null; crude_d4: number | null; cush_d4: number | null
  crude_mb: number | null; cush_mb: number | null; crude_dev_mb: number | null; cush_dev_mb: number | null
  s12: number | null; s13: number | null; s16: number | null; s13_d4: number | null
  scarcity: number | null; scarcity_pct: number | null; scarcity_long: number | null; scarcity_long_pct: number | null
  curve_resid: number | null; brent_wti: number | null
  hedge_z: number | null; pmpu_z: number | null; sd_z: number | null; mm_z: number | null
  hedge_net: number | null; mm_net: number | null; proxy_mb: number | null
}

export interface WeeklySeries {
  date: string[]; regime: Array<Regime | null>
  crude_sa: Array<number | null>; cush_sa: Array<number | null>; crude_mb: Array<number | null>; cush_mb: Array<number | null>
  s12: Array<number | null>; s13: Array<number | null>; s16: Array<number | null>
  scarcity: Array<number | null>; scarcity_long: Array<number | null>
  pmpu: Array<number | null>; sd: Array<number | null>; mm: Array<number | null>; hedge: Array<number | null>
  proxy: Array<number | null>; brent_wti: Array<number | null>; price: Array<number | null>
}

export interface InventoryHedger {
  generated_at: string;
  method_version: number;
  stale?: boolean
  inputs: Record<string, unknown> & { cl1_cl6: Span | null; cl1_cl2: Span | null; crude: Span | null; cush: Span | null; cot: Span }
  timing: { decisions: number; inventory_violations: number; cot_violations: number; entry_violations: number; rule: string }
  observed_vs_inferred: Array<{ item: string; kind: 'observed' | 'derived' | 'latent' | 'inferred'; note: string }>
  settings: {
    horizons: number[];
    horizon_labels: Record<string, string>;
    outcomes: Outcome[];
    outcome_labels: Record<Outcome, string>
    features: Record<string, string>;
    models: string[];
    eras: string[];
    era_notes: Record<string, string>
    q_support: number;
    core_checks: string[];
    check_labels: Record<string, string>
    regimes: Regime[];
    regime_labels: Record<Regime, string>;
    regime_rules: Record<Regime, string>;
    costs: {
      base: { label: string };
      stress: { label: string }
    }
  }
  current: Current
  storage: {
    crude_sa: Record<'s12' | 's13', StorageFit>;
    cush_sa: Record<'s12' | 's13', StorageFit>;
    cl1_cl6: Record<string, unknown> & {
      first?: string;
      last?: string
    }
  }
  attribution: Attribution
  inferred: Record<'pmpu' | 'sd' | 'hedge', {
    n: number;
    level_corr: number | null;
    change_corr: number | null;
    change13_corr: number | null;
    change13_slope: number | null;
    change13_t: number | null
  }>
  lead_lag: Record<'crude' | 'cush', Record<Outcome, LeadLag>>
  price_vs_spread: Record<string, { n: number; corr: number | null; beta: number | null; t: number | null; sd_cl: number; sd_sp: number }>
  regimes: { crude: RegimeStudy; cushing: RegimeStudy }
  tests: Test[]
  null: { tests: number; share_05: number | null; share_01: number | null }
  series: WeeklySeries
  verdict: {
    tests: number;
    supported: number;
    fragile: number;
    not_supported: number;
    insufficient: number;
    raw_p05: number;
    min_q_insample: number | null;
    min_q_oos: number | null;
    supported_ids: string[];
    top: string[];
    signal: string
  }
  caveats: string[]
}

export interface Curve { test: string; days: string[]; net: number[] }
