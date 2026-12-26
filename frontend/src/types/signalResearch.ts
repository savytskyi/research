// Shapes returned by the research endpoints of /api/trading-signals (trading_signals/research.py).
import type { ConditionNode, Observation, SignalClass, SignalHorizon, SignalUsage } from '../../shared/types/tradingSignals'

export type TestClass = 'pit' | 'partial' | 'revised' | 'insufficient'
export type SampleWarning = 'none' | 'too_few' | 'small' | 'adequate'
export type Group = 'further_testing' | 'weak_or_inconsistent' | 'cannot_evaluate'
export type Tier = 'point_in_time' | 'exploratory_partial' | 'exploratory_revised' | 'insufficient'
export type ValidationGroup = 'further_validation' | 'fragile' | 'no_evidence' | 'cannot_evaluate'

export type Describe = { n: number; mean?: number; median?: number; sd?: number | null; p05?: number; p25?: number; p75?: number; p95?: number }
export type Rate = { n: number; rate: number | null }
export type Pair = { event: Describe; baseline: Describe }
export type RatePair = { event: Rate; baseline: Rate; ci?: number[] | null }

export type HorizonStats = {
  h: number; n_events: number; n_independent: number; n_baseline: number; warning: SampleWarning
  return: Pair & { all_events_mean: number | null; mean_ci: number[] | null; median_ci: number[] | null; excess: number | null
    excess_ci: number[] | null; p_random: number | null }
  up_share: RatePair
  hit_rate?: RatePair
  excursion: { basis: string; favorable?: Pair; adverse?: Pair; up?: Pair; down?: Pair }
  volatility?: {
    rv: Pair & { mean_ci: number[] | null; excess: number | null; excess_ci: number[] | null; p_random: number | null }
    vol_ratio: Pair & { expansion: RatePair; compression: RatePair }
    rv_minus_ovx: Pair
  }
  tails: Record<'tail_up' | 'tail_down' | 'jump' | 'large', RatePair>
  usd?: { basis: string; change: Pair; max_rise: Pair; max_fall: Pair; entry_price: Pair }
  distribution?: { return_edges: number[]; event: number[]; baseline: number[] }
  rv_distribution?: { edges: number[]; event: number[]; baseline: number[] }
}

export type Effect = { measure: string; value: number | null; ci: number[] | null; p: number | null }
export type Era = { start: string; end: string; n: number; n_baseline: number; event_mean: number | null; baseline_mean: number | null; excess: number | null }
export type Stability = { score: number | null; eras_used: number; agreeing: number | null; note: string }
export type RegimeCell = { n: number; n_baseline: number; ret: number | null; ret_baseline: number | null; rv: number | null; rv_baseline: number | null }

export type Counts = {
  days: number; unknown_days: number; holding_days: number; decided_first: string | null; decided_last: string | null
  onsets: number; onsets_other_basis: number; other_basis: string; onsets_with_outcome: number; independent_primary: number
  first_onset: string | null; last_onset: string | null; onsets_after_price_history: number; by_year: Record<string, number>
}

export type Outcome = { ret: number; up: number; down: number; rv: number | null; tail_up?: boolean; tail_down?: boolean; jump?: boolean
  vol_ratio?: number; rv_minus_ovx?: number; usd?: number; usd_up?: number; usd_down?: number; price?: number | null; ovx?: number }

// Robustness (trading_signals/robustness.py)
export type TestResult = {
  n_clusters: number; n_onsets: number; n_baseline: number; event: number | null; baseline: number | null; excess: number | null
  ci: number[] | null; p: number | null; p_cluster?: number | null; ci_year?: number[] | null; p_year?: number | null; n_years?: number
  q?: number; q_primary?: number
}
export type RobustTest = TestResult & {
  measure: string; label: string; h: number; excluding_2008_2020: TestResult
  periods: Array<TestResult & { label: string; start: string; end: string }>
  leave_one_out: (TestResult & { removed: { first: string; onsets: number; value: number }; sign_survives: boolean; ci_survives: boolean }) | null
  cluster_list: Array<{ first: string; last: string; onsets: number; value: number }> | null
}
export type Check = { key: string; label: string; passed: boolean | null; detail: string }
export type Verdict = { measure: string; checks: Check[]; passed: number; applicable: number; robust: boolean; sign: number | null
  excess?: number | null; ci?: number[] | null; q?: number | null; q_primary?: number | null; p?: number | null }
export type TailMeasure = { label: string; kind: 'mean' | 'rate'; n_clusters: number; n_onsets: number; event: number | null; baseline: number | null
  excess: number | null; ci: number[] | null; p: number | null; q?: number }
export type Quantiles = Record<'p05' | 'p25' | 'p50' | 'p75' | 'p95', number>
export type TailHorizon = { h: number; n_clusters: number; baseline_return_quantiles?: Record<string, number>; measures: Record<string, TailMeasure>
  quantiles?: Record<string, { event: Quantiles | null; baseline: Quantiles | null }> } | null
export type Overlap = { other: string; phi: number | null; onset_share: number | null }
export type Robustness = {
  tests: Record<string, Record<string, RobustTest>>;
  verdict: Verdict;
  verdict_rv: Verdict | null
  horizon_profile: Record<string, {
    by_h: Record<string, {
      excess: number | null;
      ci: number[] | null;
      q?: number;
      event: number | null;
      baseline: number | null
    }>
    horizons_excluding_baseline: string[];
    differs_across_horizons: boolean
  }> | null
  overlaps: Overlap[]
}
export type ValidationItem = { id: string; title: string; classification: SignalClass; tier: Tier; group: ValidationGroup; measure: string
  excess: number | null; ci: number[] | null; ci_year: number[] | null; p: number | null; q: number | null; q_primary: number | null
  clusters: number; onsets: number; passed: number; applicable: number; failed: string[]; rv_robust: boolean; overlaps: string[]
  first_method_ci_excluded: boolean; rank: number }
export type StressWindow = { label: string; start: string; end: string; sessions: number; contracts: string[]; rolls: number
  rank1_first: number | null; rank1_last: number | null; rank1_min: number | null; rank1_change_usd: number | null; rank1_change_pct: number | null
  rank1_worst_day_pct: number | null; rank1_nonpositive_days: string[]; held_min_price: number; holding_usd: number | null; holding_pct: number | null
  holding_worst_day_pct: number | null; back_adjusted_change: number | null }
export type PriceAudit = {
  nonpositive_settlements: Array<{ day: string; rank: number; price: number }>; held_min_price: [number, string] | null; held_nonpositive: string[]
  min_sessions_to_last_trade_held: number | null
  largest_daily_returns: Array<{ day: string; contract: string; ret_pct: number; usd: number; held_price: number }>
  reference_expiries: Array<{ contract: string; exchange: string; inferred: string | null; ok: boolean }>
  calendar_corrections: { repeated_rows: number; repeated_rows_by_reason: Record<string, number>; overrides: Record<string, string>
    expiries_changed: Array<{ uncorrected?: string; corrected?: string }> }
  stress_windows: StressWindow[]; note: string
}
export type EventRow = {
  day: string; state: string; entry: string | null; contract?: string | null; price?: number | null; independent?: boolean
  regime?: { trend: string | null; vol: string | null; curve: string | null }; rv20_trailing?: number | null; ovx?: number | null
  outcomes?: Record<string, Outcome | null>
}

export type RuleRow = {
  id: string; title: string; family: string; classification: SignalClass; usage: SignalUsage; horizons: SignalHorizon[]
  category: TestClass; category_label: string; data_cls: TestClass; category_reason: string | null; event_basis: 'confirmed' | 'activated'
  notes: string[]; counts: Counts; warning: SampleWarning; primary_effect: Effect; stability: Stability
  headline: { h: number; n: number; ret_mean: number | null; ret_baseline: number | null; hit_rate: number | null; hit_baseline: number | null
    rv_mean: number | null; rv_baseline: number | null; large: number | null; large_baseline: number | null
    usd_mean?: number | null; usd_baseline?: number | null; mae_usd?: number | null; mae_usd_baseline?: number | null }
  tier?: Tier; tier_label?: string; verdict?: Verdict | null; verdict_rv?: Verdict | null; overlaps?: Overlap[]
}

export type RankItem = { id: string; title: string; classification: SignalClass; category: TestClass; score: number; rank: number
  components: Record<string, number>; group: Group; why: string; independent: number; warning: SampleWarning }

export type SourceInfo = { label: string; cls: TestClass; vintages: string; reconstruction: string; limitations: string; licensing: string
  coverage: { first: string | null; last: string | null; observations: number; release_vintages?: string } | null }

type ProspectiveHistory =
  | { available: false; reason?: string }
  | { available: true; counts_by_registry?: undefined }
  | {
    available: true
    counts_by_registry: Record<string, { transitions: number; candidate_activations: number; confirmations: number; episodes: number }>
    evaluations: number; first: string | null; last: string | null; note: string
    listed_sessions: number; listed_first: string | null; listed_last: string | null
    history_limit: number; history_truncated: boolean
    events: Array<{
      signal_id: string; evaluation_id: number; evaluated_at: string; registry_digest: string
      transition: 'triggered' | 'candidate' | 'confirmed'; state: string; episode_start: boolean
      sessions_after: number; matured: number[]
    }>
  }

export type ResearchReport = {
  version: string;
  run_id: number;
  generated_at: string;
  registry_digest: string;
  engine_version: string;
  registry_current: boolean
  current_registry_digest?: string
  obsolete_reason?: string | null
  params: { start: string; end: string; provenance?: 'strict' | 'reconstructed'; eval_time: string; roll_days: number; horizons: number[] }
  research_days: number;
  disclaimer: string;
  documentation: string
  prices: { source: string; first: string; last: string; sessions: number; missing_returns: number; method: string; limitation: string
    calendar_check: Record<'rule' | 'one_session_earlier' | 'one_session_later', { checked: number; matched: number; rate: number | null }>
    spread_calendar_check?: Record<'rule' | 'one_session_earlier' | 'one_session_later', { checked: number; matched: number; rate: number | null }>
    repeated_rows_removed?: number; audit?: PriceAudit }
  tiers?: Record<Tier | 'prospective', string>
  validation?: { items: ValidationItem[]; groups: Record<ValidationGroup, string>; method: string } | null
  robustness?: {
    tests: { all: number; primary: number; tail: number };
    fdr: number;
    min_clusters: number
    periods: Array<{ start: string; end: string; label: string }>;
    crisis_years: string[]
    overlap: {
      pairs: Array<{
        a: string;
        b: string;
        phi: number | null;
        onset_share_a: number | null;
        onset_share_b: number | null;
        onsets_a: number;
        onsets_b: number
      }>;
      note: string
    }
  } | null
  priority?: Array<{
    id: string;
    title: string;
    tier: Tier;
    classification: SignalClass;
    tail: Record<string, TailHorizon>;
    profile: Robustness['horizon_profile']
  }>
  classes: Record<TestClass, string>;
  class_counts: Record<TestClass, number>
  rules: RuleRow[]
  ranking: { method: string; weights: Record<string, number>; items: RankItem[] }
  groups: Partial<Record<Group, string[]>>
  gaps: Array<{ source: string; label: string; cls: TestClass; rules: string[]; limitation: string; fix: string | null }>
  prospective: ProspectiveHistory
  sources: Record<string, SourceInfo>
}

export type FeasibilityRule = {
  id: string; cls: TestClass; label: string; event_basis: string; notes: string[]; activation_decidable: boolean
  confirmation_decidable: boolean; invalidation_decidable: boolean; joint_first: string | null; joint_last: string | null
  inputs: Array<{ metric: string; label: string; cadence: string; source: string; cls: TestClass; role: string[] }>
  sources: Array<SourceInfo & { id: string }>
}

export type ResearchSignal = {
  rule: Omit<RuleRow, 'horizons' | 'headline'> & {
    horizons: HorizonStats[];
    horizons_rule: SignalHorizon[];
    eras: Era[];
    regimes: Record<'trend' | 'vol' | 'curve', Record<string, RegimeCell>>;
    events: EventRow[]
    robustness?: Robustness;
    tail?: Record<string, TailHorizon> | null
  }
  feasibility: FeasibilityRule | null
  definition: { description: string; rationale: string; thresholds: Record<string, unknown> } | null
  episodes: Array<{ state: string; start: string; end: string; days: number }>
  run: { id: number; created_at: string; registry_digest: string; start: string; end: string }
  disclaimer: string
}

export type ResearchEvent = {
  record: { activation: ConditionNode; confirmation: ConditionNode | null; invalidation: ConditionNode | null; observations: Observation[]
    state: string; strength: number | null; reasons: string[]; triggered_by: Array<{ label: string; value: unknown }> }
  evaluated_at: string; providers: Record<string, { status: string; error?: string; point_in_time?: string }>
  reproduce: { stored_digest: string; recomputed_digest: string; reproducible: boolean }
  note: string
}
