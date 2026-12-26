// /api/positioning-research (positioning_research/api.py). Returns are log returns (fractions).

export type Market = 'wti' | 'brent'
export type Status = 'supported' | 'fragile' | 'rejected' | 'insufficient'
export type Kind = 'continuous' | 'extreme_high' | 'extreme_low'

export interface Hypothesis {
  id: string
  market: Market
  group: string // pmpu | sd | mm | oth | div
  feature: string
  pct: string | null
  kind: Kind
  timing: 'own' | 'x'
  label: string
}

export interface Bucket {
  n: number
  n_indep?: number
  mean?: number
  median?: number
  hit?: number
  hit_ci?: [number | null, number | null]
  mean_ci?: [number, number] | null
  mae_mean?: number
  mae_worst?: number
  mfe_mean?: number
  sd?: number | null
  range?: [number | null, number | null]
}

export interface Controls { n: number; coef: number; t: number; p: number | null }
export interface Regime { n: number; n_indep?: number; slope?: number; t?: number; diff?: number }

export interface InSample {
  n: number
  n_indep: number
  p: number | null
  effect: number
  controls?: Controls
  regimes: Record<string, Regime>
  ex_crisis?: { n: number; effect: number; p: number | null } | null
  // continuous
  slope?: number
  t_hac?: number
  p_hac?: number | null
  p_nonoverlap?: number | null
  ic?: number | null
  r2?: number
  quintiles?: Bucket[]
  // extremes
  diff_neutral?: number
  diff_all?: number
  ci_neutral?: [number, number] | null
  ci_all?: [number, number] | null
  p_boot?: number | null
  p_boot_all?: number | null
  hit_p?: number | null
  event?: Bucket
  neutral?: Bucket
}

export interface Simulation {
  first: string
  last: string
  sessions: number
  active_share: number
  ann_return_gross: number
  ann_return_net: number
  ann_vol: number
  sharpe_gross: number | null
  sharpe_net: number | null
  max_dd_net: number
  total_cost: number
  turnover_per_year: number | null
  t_net: number | null
  p_net: number | null
  alpha_ann: number | null
  alpha_t: number | null
  beta: number | null
  trades: number
  trade_hit: number | null
  trade_mean: number | null
}

export interface OutOfSample {
  first: string
  n: number
  active: number
  r2_oos?: number
  cw_t?: number | null
  cw_p?: number | null
  decision_mean: number | null
  decision_hit: number | null
  long_share?: number
}

export interface Test {
  id: string
  hyp: string
  h: number
  status: Status
  insufficient?: boolean
  n?: number
  insample?: InSample
  oos?: OutOfSample | null
  simulation_reason?: string
  sim?: { base?: Simulation | null; stress?: Simulation | null }
  eras_agree?: number
  eras_n?: number
  first?: string
  last?: string
  q?: number | null
  holm?: number | null
  p_oos?: number | null
  q_oos?: number | null
  checks?: Record<string, boolean>
  passed?: number
}

export interface DistBucket { n: number; mean?: number; median?: number; hit?: number; quantiles?: Record<string, number>; hist?: number[] }
export interface Distribution { edges: number[]; low: DistBucket; neutral: DistBucket; high: DistBucket; all: DistBucket }

export interface Corr { n: number; corr: number | null; t: number | null; p: number | null }
export interface LeadLagRow { contemporaneous: Corr | null; naive_next_week: Corr | null; tradable_1w: Corr | null }

export interface Baseline {
  n: number
  n_indep: number
  mean: number | null
  median: number | null
  hit: number | null
  mean_ci: [number, number] | null
  p_mean: number | null
  mae_mean: number | null
  quantiles: Record<string, number> | null
  all_sessions: { n: number; mean: number | null; median: number | null; hit: number | null }
}

export interface TimingAudit {
  reports: number
  decisions: number
  first: string
  last: string
  holiday_shifted: number
  shutdown_delayed: number
  backlog_skipped: number
  entry_after_release_violations: number
  median_days_position_to_entry: number
}

export interface PositioningResearch {
  generated_at: string
  method_version: number
  fingerprint: string
  stale: boolean
  inputs: {
    prices: {
      cl_eia: {
        first: string;
        last: string
      };
      cl_ibkr: {
        first: string | null;
        last: string | null
      };
      spot_info_only: {
        first: string | null;
        last: string | null;
        sessions: number
      }
    }
    timing: Record<Market, TimingAudit>
  }
  settings: {
    window_reports: number
    min_history: number
    horizons: number[]
    horizon_labels: Record<string, string>
    high: number
    low: number
    neutral: [number, number]
    eras: string[]
    min_train: number
    min_train_events: number
    costs: Record<'base' | 'stress', { trade: number; roll: number; label: string }>
    q_support: number
    core_checks: string[]
    check_labels: Record<string, string>
    boot_reps: number
  }
  baseline: Record<string, Baseline>
  hypotheses: Hypothesis[]
  tests: Test[]
  distributions: Record<string, Distribution>
  lead_lag: Record<Market, Record<string, Record<'d1_raw' | 'z', LeadLagRow>>>
  null: { tests: number; reject_05: number | null; reject_01: number | null; shifts: number }
  caveats: string[]
  verdict: { counts: Record<Status, number>; tests: number; min_q: number | null; min_q_oos: number | null; text: string; ranking: string[] }
}

export interface Curve { test: string; days: string[]; net: number[]; gross: number[]; long_only: (number | null)[] }
